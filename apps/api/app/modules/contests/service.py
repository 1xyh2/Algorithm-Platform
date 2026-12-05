from __future__ import annotations

import datetime as dt
import hashlib
import logging
import secrets
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, cast

from redis import Redis
from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.clock import get_clock_now, normalize_utc_naive
from app.core.config import Settings
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.contest import (
    Contest,
    ContestParticipant,
    ContestProblem,
    ContestTargetClass,
)
from app.models.org_user import User, utc_now
from app.models.problem import Problem, ProblemTopicTag, TestBundle
from app.models.submission import Submission, SubmissionDetail
from app.modules.audit.context import get_audit_request_context
from app.modules.audit.recorder import emit_post_commit_audit, stage_audit_event
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import assert_same_org_or_404
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role, UserStatus
from app.modules.contests.exam import (
    count_unacknowledged_alerts,
    ensure_student_exam_session_bound,
    get_active_student_exam_lock,
    parse_proctor_alerts,
    session_prefix,
)
from app.modules.contests.schemas import (
    ActiveExamLockResponse,
    ContestAnnouncementCreateRequest,
    ContestAnnouncementResponse,
    ContestConfigWarning,
    ContestCreateRequest,
    ContestExtendRequest,
    ContestProblemDetailResponse,
    ContestProblemInput,
    ContestProblemNavItem,
    ContestRegisterRequest,
    ContestSubmissionItemResponse,
    ContestSubmissionListResponse,
    ContestTargetClassResponse,
    ContestUpdateRequest,
    ContestWhitelistUserResponse,
    ExamEnterResponse,
    ProctorAlertResponse,
    ProctorAlertsAcknowledgeResponse,
    StudentContestDetailResponse,
    StudentContestListResponse,
    StudentContestParticipantSummary,
    StudentContestProblemSummary,
    StudentContestSummaryResponse,
    TeachContestDetailResponse,
    TeachContestListResponse,
    TeachContestParticipantResponse,
    TeachContestProblemResponse,
    TeachContestProctorParticipantResponse,
    TeachContestProctorResponse,
    TeachContestSummaryResponse,
)
from app.modules.contests.scoring import (
    ContestStatus,
    EffectiveContestPhase,
    EnrolledVia,
    EnrollmentMode,
    ParticipationStatus,
    ScoringMode,
    default_problem_label,
    default_wrong_penalty,
    derive_effective_contest_phase,
    is_scoreboard_frozen,
    normalize_problem_label,
    should_mask_oi_submission,
)
from app.modules.contests.standings import (
    StandingsViewScope,
    etag_matches_if_none_match,
    format_standings_etag,
    read_or_rebuild_standings_payload,
    refresh_contest_standings_cache,
)
from app.modules.judge_transport import (
    STREAM_JOBS_NORMAL,
    build_submission_job_envelope,
    enqueue_judge_job,
    generate_job_id,
)
from app.modules.orgs.quotas import (
    acquire_org_judge_slot,
    assert_org_active_for_execution,
    is_mysql_session,
    judge_concurrency_exceeded_error,
    release_org_judge_slot,
)
from app.modules.orgs.schemas import ClassStatus
from app.modules.orgs.service import get_authorized_teach_class
from app.modules.problems.limits import compute_all_effective_limits, compute_effective_limits
from app.modules.problems.schemas import (
    EffectiveLimitResponse,
    ProblemDifficulty,
    ProblemStatus,
    ProblemVisibility,
)
from app.modules.problems.service import (
    _choose_primary_statement,
    can_view_problem,
    problem_to_detail,
    verify_active_test_bundle_for_publish,
)
from app.modules.submissions.domain import (
    SubmissionValidationError,
    normalize_submission_language,
    validate_submission_source_code,
)
from app.modules.submissions.schemas import SubmissionCreateRequest, SubmissionSummaryResponse
from app.modules.submissions.service import (
    _mark_enqueue_failure_terminal,
    _rate_limit_error,
    submission_to_summary,
)
from app.modules.submissions.store import (
    acquire_submission_rate_limit,
    rollback_submission_rate_limit,
)

logger = logging.getLogger(__name__)


def _effective_now(now_utc: dt.datetime | None) -> dt.datetime:
    return normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())


def _problem_primary_title(problem: Problem) -> str:
    primary = _choose_primary_statement(problem.statements)
    return primary.title if primary is not None else problem.problem_code


def _build_org_audit_event(
    scoped: OrgScopedAuthContext,
    *,
    native_event_type: str,
    resource_type: str,
    resource_id: str | int,
    action: str,
    metadata: dict[str, Any] | None = None,
) -> AuditEvent:
    if scoped.is_acting_org:
        return AuditEvent(
            event_type="super_admin.org_write",
            actor_user_id=scoped.actor_user.id,
            actor_username=scoped.actor_user.username,
            actor_role=scoped.actor_user.role.value,
            target_org_id=scoped.org_id,
            resource_type=resource_type,
            resource_id=str(resource_id),
            metadata={"action": action, **(metadata or {})},
        )
    return AuditEvent(
        event_type=native_event_type,
        actor_user_id=scoped.actor_user.id,
        actor_username=scoped.actor_user.username,
        actor_role=scoped.actor_user.role.value,
        target_org_id=scoped.org_id,
        resource_type=resource_type,
        resource_id=str(resource_id),
        metadata=dict(metadata or {}),
    )


def _get_teacher_class_ids(db: Session, scoped: OrgScopedAuthContext) -> set[int]:
    if scoped.actor_user.role != Role.TEACHER:
        return set()
    rows = (
        db.execute(
            select(ClassTeacher.class_id).where(
                ClassTeacher.org_id == scoped.org_id,
                ClassTeacher.teacher_id == scoped.actor_user.id,
            )
        )
        .scalars()
        .all()
    )
    return {int(cid) for cid in rows}


def _student_enrolled_class_ids(db: Session, *, org_id: int, student_id: int) -> set[int]:
    rows = (
        db.execute(
            select(ClassStudent.class_id)
            .join(Classroom, Classroom.id == ClassStudent.class_id)
            .where(
                ClassStudent.org_id == org_id,
                Classroom.org_id == org_id,
                ClassStudent.student_id == student_id,
            )
        )
        .scalars()
        .all()
    )
    return {int(cid) for cid in rows}


def _validate_time_and_exam_invariants(
    *,
    start_at: dt.datetime,
    end_at: dt.datetime,
    freeze_minutes_before_end: int,
    enrollment_mode: EnrollmentMode,
    is_exam_mode: bool,
    access_code: str | None,
) -> None:
    if end_at <= start_at:
        raise ApiError(
            422,
            "INVALID_TIME_WINDOW",
            "Contest end_at must be strictly later than start_at",
        )
    duration_minutes = (end_at - start_at).total_seconds() / 60.0
    if freeze_minutes_before_end < 0 or freeze_minutes_before_end >= duration_minutes:
        raise ApiError(
            422,
            "INVALID_FREEZE_WINDOW",
            "freeze_minutes_before_end must be strictly less than contest duration in minutes",
        )
    if is_exam_mode and enrollment_mode == EnrollmentMode.ORG_OPEN:
        raise ApiError(
            422,
            "EXAM_MODE_INVALID_ENROLLMENT",
            "Exam Mode contests must use 'classes' or 'whitelist' enrollment mode",
        )
    if access_code is not None and enrollment_mode != EnrollmentMode.ORG_OPEN:
        raise ApiError(
            422,
            "ACCESS_CODE_ONLY_FOR_ORG_OPEN",
            "access_code is only supported when enrollment_mode is 'org_open'",
        )


def _load_contest_with_relations(
    db: Session,
    contest_id: int,
    *,
    for_update: bool = False,
) -> Contest | None:
    stmt = (
        select(Contest)
        .options(
            selectinload(Contest.creator),
            selectinload(Contest.problem_links)
            .selectinload(ContestProblem.problem)
            .selectinload(Problem.statements),
            selectinload(Contest.problem_links)
            .selectinload(ContestProblem.problem)
            .selectinload(Problem.active_test_bundle),
            selectinload(Contest.target_classes).selectinload(ContestTargetClass.classroom),
            selectinload(Contest.participants).selectinload(ContestParticipant.user),
        )
        .where(Contest.id == contest_id)
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def _assert_teach_contest_access(
    db: Session,
    scoped: OrgScopedAuthContext,
    contest: Contest,
    *,
    require_write: bool = False,
    for_update: bool = False,
) -> set[int]:
    assert_same_org_or_404(contest.org_id, scoped.org_id)
    if scoped.actor_user.role != Role.TEACHER:
        return set()

    teacher_class_ids = _get_teacher_class_ids(db, scoped)
    if for_update:
        target_class_rows = (
            db.execute(
                select(ContestTargetClass.class_id)
                .where(ContestTargetClass.contest_id == contest.id)
                .with_for_update()
            )
            .scalars()
            .all()
        )
        target_class_ids = {int(cid) for cid in target_class_rows}
    else:
        target_class_ids = {int(tc.class_id) for tc in contest.target_classes}

    is_creator = contest.created_by == scoped.actor_user.id

    if target_class_ids:
        if not require_write:
            if bool(target_class_ids & teacher_class_ids):
                return teacher_class_ids
            raise ApiError(403, "FORBIDDEN", "You are not authorized to access this contest")
        if target_class_ids.issubset(teacher_class_ids):
            return teacher_class_ids
        raise ApiError(
            403,
            "FORBIDDEN",
            "You cannot modify a contest targeting classes you are not assigned to",
        )

    if contest.enrollment_mode == EnrollmentMode.CLASSES.value:
        if is_creator and contest.status == ContestStatus.DRAFT.value:
            return teacher_class_ids
        raise ApiError(
            403,
            "FORBIDDEN",
            "You are not authorized to access this contest"
            if not require_write
            else "You are not authorized to modify this contest",
        )

    if is_creator:
        return teacher_class_ids
    if (
        not require_write
        and contest.enrollment_mode == EnrollmentMode.ORG_OPEN.value
        and contest.status != ContestStatus.DRAFT.value
    ):
        return teacher_class_ids
    raise ApiError(
        403,
        "FORBIDDEN",
        "You are not authorized to access this contest"
        if not require_write
        else "You are not authorized to modify this contest",
    )


def _get_authorized_teach_contest(
    db: Session,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    *,
    require_write: bool = False,
    for_update: bool = False,
) -> tuple[Contest, set[int]]:
    contest = _load_contest_with_relations(db, contest_id, for_update=for_update)
    if contest is None:
        raise ApiError(404, "NOT_FOUND", "Contest not found")
    teacher_class_ids = _assert_teach_contest_access(
        db,
        scoped,
        contest,
        require_write=require_write,
        for_update=for_update,
    )
    return contest, teacher_class_ids


def _parse_announcements(raw_items: Any) -> list[ContestAnnouncementResponse]:
    if not isinstance(raw_items, list):
        return []
    out: list[ContestAnnouncementResponse] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        ann_id = str(item.get("id") or "")
        content = str(item.get("content") or "")
        created_at = str(item.get("created_at") or "")
        if not ann_id or not content:
            continue
        out.append(
            ContestAnnouncementResponse(
                id=ann_id,
                author_user_id=int(item.get("author_user_id") or 0),
                author_name=str(item.get("author_name") or ""),
                content=content,
                created_at=created_at,
            )
        )
    return out


def _build_contest_warnings(contest: Contest) -> list[ContestConfigWarning]:
    ordered_links = sorted(contest.problem_links, key=lambda link: (link.sort_order, link.id))
    warnings: list[ContestConfigWarning] = []
    kind_label = "exam" if contest.is_exam_mode else "contest"
    for link in ordered_links:
        prob = link.problem
        if prob.visibility in ("platform_public", "org_only"):
            warnings.append(
                ContestConfigWarning(
                    code="NON_PRIVATE_PROBLEM_IN_CONTEST",
                    severity="warning",
                    problem_id=prob.id,
                    problem_code=prob.problem_code,
                    label=link.label,
                    visibility=cast(ProblemVisibility, prob.visibility),
                    message=(
                        f"Problem {link.label} ({prob.problem_code}) has visibility "
                        f"'{prob.visibility}' and may already be visible to students outside this {kind_label}."
                    ),
                )
            )
    return warnings


def _restrict_student_ids_for_partial_teacher(
    db: Session,
    scoped: OrgScopedAuthContext,
    contest: Contest,
    teacher_class_ids: set[int],
) -> set[int] | None:
    if scoped.actor_user.role != Role.TEACHER:
        return None
    target_class_ids = {int(tc.class_id) for tc in contest.target_classes}
    if not target_class_ids or target_class_ids.issubset(teacher_class_ids):
        return None
    allowed_cids = target_class_ids & teacher_class_ids
    if not allowed_cids:
        return set()
    rows = (
        db.execute(
            select(ClassStudent.student_id).where(
                ClassStudent.org_id == contest.org_id,
                ClassStudent.class_id.in_(allowed_cids),
            )
        )
        .scalars()
        .all()
    )
    return {int(uid) for uid in rows}


def _build_teach_contest_summary(
    contest: Contest,
    *,
    now: dt.datetime,
    visible_class_ids: set[int] | None = None,
    visible_student_ids: set[int] | None = None,
) -> TeachContestSummaryResponse:
    effective_status = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    target_classes = [
        tc
        for tc in contest.target_classes
        if visible_class_ids is None or int(tc.class_id) in visible_class_ids
    ]
    participants = [
        p
        for p in contest.participants
        if visible_student_ids is None or int(p.user_id) in visible_student_ids
    ]
    active_count = sum(
        1
        for p in participants
        if p.participation_status == ParticipationStatus.ACTIVE.value or p.submission_count > 0
    )
    announcements = _parse_announcements(contest.announcements_json)
    warnings = _build_contest_warnings(contest)
    unack_alerts = sum(
        count_unacknowledged_alerts(p.proctor_alerts_json) for p in participants
    )
    return TeachContestSummaryResponse(
        id=contest.id,
        org_id=contest.org_id,
        title=contest.title,
        description=contest.description,
        created_by=contest.created_by,
        created_by_username=contest.creator.username,
        created_by_display_name=contest.creator.display_name,
        scoring_mode=ScoringMode(contest.scoring_mode),
        enrollment_mode=EnrollmentMode(contest.enrollment_mode),
        has_access_code=bool(contest.access_code),
        status=ContestStatus(contest.status),
        effective_status=effective_status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        freeze_minutes_before_end=int(contest.freeze_minutes_before_end),
        unfrozen_at=contest.unfrozen_at,
        upsolving_enabled=bool(contest.upsolving_enabled),
        is_exam_mode=bool(contest.is_exam_mode),
        hide_standings_from_students=bool(contest.hide_standings_from_students),
        disclose_exam_rank_to_students=bool(contest.disclose_exam_rank_to_students),
        lock_workspace_tree=bool(contest.lock_workspace_tree),
        single_device_lock=bool(contest.single_device_lock),
        problem_count=len(contest.problem_links),
        target_class_count=len(target_classes),
        participant_count=len(participants),
        active_participant_count=active_count,
        announcement_count=len(announcements),
        warning_count=len(warnings),
        unacknowledged_alert_count=unack_alerts,
        server_time_utc=now,
        created_at=contest.created_at,
        updated_at=contest.updated_at,
    )


def _build_teach_contest_detail(
    db: Session,
    scoped: OrgScopedAuthContext,
    contest: Contest,
    *,
    teacher_class_ids: set[int],
    now: dt.datetime,
) -> TeachContestDetailResponse:
    visible_student_ids = _restrict_student_ids_for_partial_teacher(
        db, scoped, contest, teacher_class_ids
    )
    target_class_ids = {int(tc.class_id) for tc in contest.target_classes}
    visible_class_ids = (
        teacher_class_ids
        if (
            scoped.actor_user.role == Role.TEACHER
            and target_class_ids
            and not target_class_ids.issubset(teacher_class_ids)
        )
        else None
    )

    summary = _build_teach_contest_summary(
        contest,
        now=now,
        visible_class_ids=visible_class_ids,
        visible_student_ids=visible_student_ids,
    )

    ordered_links = sorted(contest.problem_links, key=lambda link: (link.sort_order, link.id))
    problems_out: list[TeachContestProblemResponse] = []
    for link in ordered_links:
        prob = link.problem
        bundle = prob.active_test_bundle
        latest_version = int(bundle.version) if bundle is not None else None
        update_available = bool(
            bundle is not None
            and link.pinned_bundle_id is not None
            and link.pinned_bundle_version is not None
            and (
                bundle.bundle_id != link.pinned_bundle_id
                or int(bundle.version) > int(link.pinned_bundle_version)
            )
        )
        problems_out.append(
            TeachContestProblemResponse(
                id=link.id,
                problem_id=prob.id,
                problem_code=prob.problem_code,
                title=_problem_primary_title(prob),
                difficulty=cast(ProblemDifficulty, prob.difficulty),
                status=cast(ProblemStatus, prob.status),
                visibility=cast(ProblemVisibility, prob.visibility),
                has_test_bundle=prob.active_test_bundle_id is not None,
                active_bundle_id=bundle.bundle_id if bundle is not None else None,
                active_bundle_version=bundle.version if bundle is not None else None,
                label=link.label,
                sort_order=link.sort_order,
                max_score=link.max_score,
                wrong_penalty=link.wrong_penalty,
                pinned_bundle_id=link.pinned_bundle_id,
                pinned_bundle_version=link.pinned_bundle_version,
                pinned_time_limit_ms=link.pinned_time_limit_ms,
                pinned_memory_limit_kb=link.pinned_memory_limit_kb,
                pinned_at=link.pinned_at,
                latest_bundle_version=latest_version,
                update_available=update_available,
            )
        )

    classes_out = [
        ContestTargetClassResponse(
            class_id=tc.classroom.id,
            class_name=tc.classroom.name,
            status=cast(ClassStatus, tc.classroom.status),
        )
        for tc in contest.target_classes
        if tc.classroom is not None
        and (visible_class_ids is None or int(tc.class_id) in visible_class_ids)
    ]
    classes_out.sort(key=lambda item: (item.class_name.lower(), item.class_id))

    whitelist_out: list[ContestWhitelistUserResponse] = []
    participants_out: list[TeachContestParticipantResponse] = []
    for part in contest.participants:
        if visible_student_ids is not None and int(part.user_id) not in visible_student_ids:
            continue
        user = part.user
        if part.enrolled_via == EnrolledVia.WHITELIST.value:
            whitelist_out.append(
                ContestWhitelistUserResponse(
                    user_id=part.user_id,
                    username=user.username,
                    display_name=user.display_name,
                    status=UserStatus(user.status),
                    participation_status=ParticipationStatus(part.participation_status),
                    submission_count=int(part.submission_count),
                )
            )
        parsed_alerts = [
            ProctorAlertResponse(**item)
            for item in parse_proctor_alerts(part.proctor_alerts_json)
        ]
        unack_count = sum(1 for item in parsed_alerts if item.acknowledged_at is None)
        participants_out.append(
            TeachContestParticipantResponse(
                user_id=part.user_id,
                username=user.username,
                display_name=user.display_name,
                enrolled_via=EnrolledVia(part.enrolled_via),
                participation_status=ParticipationStatus(part.participation_status),
                submission_count=int(part.submission_count),
                score=int(part.score),
                solved_count=int(part.solved_count),
                penalty=int(part.penalty),
                last_effective_at=part.last_effective_at,
                problem_states=dict(part.problem_states_json or {}),
                active_exam_ip=part.active_exam_ip,
                active_exam_session_prefix=session_prefix(part.active_exam_session_id),
                proctor_alerts=parsed_alerts,
                unacknowledged_alert_count=unack_count,
                joined_at=part.joined_at,
            )
        )
    whitelist_out.sort(key=lambda item: (item.username.lower(), item.user_id))
    participants_out.sort(
        key=lambda item: (
            -item.score,
            item.penalty,
            item.last_effective_at or dt.datetime.max,
            item.username.lower(),
        )
    )

    return TeachContestDetailResponse(
        **summary.model_dump(),
        access_code=contest.access_code,
        problems=problems_out,
        target_classes=classes_out,
        whitelist_users=whitelist_out,
        participants=participants_out,
        announcements=_parse_announcements(contest.announcements_json),
        warnings=_build_contest_warnings(contest),
    )


def _validate_and_replace_contest_problems(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest: Contest,
    items: Sequence[ContestProblemInput],
    testcases_dir: str | Path,
    now: dt.datetime,
) -> None:
    if contest.status == ContestStatus.SCHEDULED.value and not items:
        raise ApiError(
            422,
            "CONTEST_NO_PROBLEMS",
            "Published contest must contain at least one problem",
        )

    normalized_items: list[tuple[int, str, int, int, int]] = []
    seen_problem_ids: set[int] = set()
    seen_labels: set[str] = set()
    mode = ScoringMode(contest.scoring_mode)

    for idx, entry in enumerate(items):
        if entry.problem_id in seen_problem_ids:
            raise ApiError(
                422,
                "DUPLICATE_PROBLEM_ID",
                "Contest problem list must not contain duplicate problem IDs",
            )
        seen_problem_ids.add(entry.problem_id)

        raw_label = entry.label if entry.label is not None else default_problem_label(idx)
        try:
            label = normalize_problem_label(raw_label)
        except ValueError as exc:
            raise ApiError(422, "INVALID_PROBLEM_LABEL", str(exc)) from exc
        if label in seen_labels:
            raise ApiError(
                422,
                "DUPLICATE_PROBLEM_LABEL",
                f"Duplicate contest problem label '{label}'",
            )
        seen_labels.add(label)

        sort_order = entry.sort_order if entry.sort_order is not None else idx
        wrong_penalty = (
            entry.wrong_penalty
            if entry.wrong_penalty is not None
            else default_wrong_penalty(mode)
        )
        normalized_items.append(
            (entry.problem_id, label, sort_order, entry.max_score, wrong_penalty)
        )

    problems_by_id: dict[int, Problem] = {}
    if seen_problem_ids:
        ordered_pids = sorted(seen_problem_ids)
        loaded = (
            db.execute(
                select(Problem)
                .options(
                    selectinload(Problem.statements),
                    selectinload(Problem.active_test_bundle),
                )
                .where(Problem.id.in_(ordered_pids))
                .order_by(Problem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        problems_by_id = {prob.id: prob for prob in loaded}

    for pid, _label, _sort_order, _max_score, _wp in normalized_items:
        prob = problems_by_id.get(pid)
        if prob is None or not can_view_problem(scoped.auth, prob):
            raise ApiError(404, "PROBLEM_NOT_FOUND", f"Problem {pid} not found")
        if prob.visibility != "platform_public" and prob.origin_org_id != scoped.org_id:
            raise ApiError(404, "PROBLEM_NOT_FOUND", f"Problem {pid} not found")
        if prob.status == "archived":
            raise ApiError(
                422,
                "PROBLEM_ARCHIVED",
                f"Archived problem {prob.problem_code} cannot be attached to a contest",
            )
        if contest.status == ContestStatus.SCHEDULED.value:
            if prob.visibility != "private" and prob.status != "published":
                raise ApiError(
                    422,
                    "PROBLEM_NOT_PUBLISHED",
                    f"Problem {prob.problem_code} must be published before attaching to a scheduled contest",
                )
            verify_active_test_bundle_for_publish(db, prob, testcases_dir=testcases_dir)

    db.execute(delete(ContestProblem).where(ContestProblem.contest_id == contest.id))
    db.flush()

    for pid, label, sort_order, max_score, wrong_penalty in normalized_items:
        db.add(
            ContestProblem(
                contest_id=contest.id,
                problem_id=pid,
                org_id=contest.org_id,
                label=label,
                sort_order=sort_order,
                max_score=max_score,
                wrong_penalty=wrong_penalty,
                created_at=now,
                updated_at=now,
            )
        )
    db.flush()


def _validate_and_replace_target_classes(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest: Contest,
    class_ids: Sequence[int],
    teacher_class_ids: set[int],
    now: dt.datetime,
) -> None:
    if contest.enrollment_mode != EnrollmentMode.CLASSES.value:
        raise ApiError(
            422,
            "ENROLLMENT_MODE_MISMATCH",
            "Target classes can only be configured when enrollment_mode is 'classes'",
        )
    deduped = list(dict.fromkeys(int(cid) for cid in class_ids))
    if len(deduped) != len(class_ids):
        raise ApiError(422, "DUPLICATE_CLASS_ID", "Target class list must not contain duplicates")
    if contest.status != ContestStatus.DRAFT.value and not deduped:
        raise ApiError(
            422,
            "CONTEST_NO_TARGET_CLASSES",
            "Published class-targeted contest must target at least one active class",
        )

    existing_class_ids = set(
        db.execute(
            select(ContestTargetClass.class_id)
            .where(ContestTargetClass.contest_id == contest.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )

    if deduped:
        classes = (
            db.execute(
                select(Classroom)
                .where(
                    Classroom.org_id == scoped.org_id,
                    Classroom.id.in_(sorted(deduped)),
                )
                .order_by(Classroom.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        classes_by_id = {cls.id: cls for cls in classes}
        for cid in deduped:
            cls = classes_by_id.get(cid)
            if cls is None:
                raise ApiError(404, "CLASS_NOT_FOUND", f"Class {cid} not found")
            if scoped.actor_user.role == Role.TEACHER and cid not in teacher_class_ids:
                raise ApiError(
                    403,
                    "FORBIDDEN",
                    "You can only target classes you are currently assigned to",
                )
            if cls.status != ClassStatus.ACTIVE.value and cid not in existing_class_ids:
                raise ApiError(
                    422,
                    "CLASS_ARCHIVED",
                    f"Archived class '{cls.name}' cannot be newly targeted",
                )

    db.execute(delete(ContestTargetClass).where(ContestTargetClass.contest_id == contest.id))
    db.flush()

    for cid in deduped:
        db.add(
            ContestTargetClass(
                contest_id=contest.id,
                class_id=cid,
                org_id=contest.org_id,
                created_at=now,
            )
        )
    db.flush()


def _validate_and_replace_whitelist(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest: Contest,
    user_ids: Sequence[int],
    now: dt.datetime,
) -> None:
    if contest.enrollment_mode != EnrollmentMode.WHITELIST.value:
        raise ApiError(
            422,
            "ENROLLMENT_MODE_MISMATCH",
            "Whitelist can only be configured when enrollment_mode is 'whitelist'",
        )
    deduped = list(dict.fromkeys(int(uid) for uid in user_ids))
    if len(deduped) != len(user_ids):
        raise ApiError(422, "DUPLICATE_USER_ID", "Whitelist must not contain duplicate user IDs")
    if contest.status != ContestStatus.DRAFT.value and not deduped:
        raise ApiError(
            422,
            "CONTEST_EMPTY_WHITELIST",
            "Published whitelist contest must include at least one active student",
        )

    if deduped:
        users = (
            db.execute(
                select(User)
                .where(
                    User.org_id == scoped.org_id,
                    User.id.in_(sorted(deduped)),
                )
                .order_by(User.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        users_by_id = {u.id: u for u in users}
        for uid in deduped:
            u = users_by_id.get(uid)
            if u is None:
                raise ApiError(404, "USER_NOT_FOUND", f"Student {uid} not found")
            if u.role != Role.STUDENT.value or u.status != UserStatus.ACTIVE.value:
                raise ApiError(
                    422,
                    "INVALID_WHITELIST_USER",
                    f"User '{u.username}' must be an active student in this organization",
                )

    existing_rows = (
        db.execute(
            select(ContestParticipant)
            .where(ContestParticipant.contest_id == contest.id)
            .order_by(ContestParticipant.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    existing_by_uid = {row.user_id: row for row in existing_rows}
    desired_set = set(deduped)

    for uid, row in existing_by_uid.items():
        if uid not in desired_set and row.enrolled_via == EnrolledVia.WHITELIST.value:
            if row.submission_count > 0:
                raise ApiError(
                    409,
                    "PARTICIPANT_HAS_SUBMISSIONS",
                    "Cannot remove a whitelisted participant who already submitted",
                )
            db.delete(row)

    db.flush()
    for uid in deduped:
        if uid not in existing_by_uid:
            db.add(
                ContestParticipant(
                    contest_id=contest.id,
                    org_id=contest.org_id,
                    user_id=uid,
                    enrolled_via=EnrolledVia.WHITELIST.value,
                    participation_status=ParticipationStatus.ENROLLED.value,
                    joined_at=now,
                    updated_at=now,
                )
            )
    db.flush()


def create_contest(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    payload: ContestCreateRequest,
    testcases_dir: str | Path,
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    start_at = normalize_utc_naive(payload.start_at)
    end_at = normalize_utc_naive(payload.end_at)
    _validate_time_and_exam_invariants(
        start_at=start_at,
        end_at=end_at,
        freeze_minutes_before_end=payload.freeze_minutes_before_end,
        enrollment_mode=payload.enrollment_mode,
        is_exam_mode=payload.is_exam_mode,
        access_code=payload.access_code,
    )

    teacher_class_ids = _get_teacher_class_ids(db, scoped)
    effective_hide_standings = (
        True if payload.is_exam_mode else bool(payload.hide_standings_from_students)
    )
    contest = Contest(
        org_id=scoped.org_id,
        title=payload.title,
        description=payload.description,
        created_by=scoped.actor_user.id,
        scoring_mode=payload.scoring_mode.value,
        enrollment_mode=payload.enrollment_mode.value,
        access_code=payload.access_code,
        status=ContestStatus.DRAFT.value,
        start_at=start_at,
        end_at=end_at,
        freeze_minutes_before_end=payload.freeze_minutes_before_end,
        upsolving_enabled=payload.upsolving_enabled,
        is_exam_mode=payload.is_exam_mode,
        hide_standings_from_students=effective_hide_standings,
        disclose_exam_rank_to_students=payload.disclose_exam_rank_to_students,
        lock_workspace_tree=payload.lock_workspace_tree,
        single_device_lock=payload.single_device_lock,
        announcements_json=[],
        standings_version=0,
        created_at=now,
        updated_at=now,
    )
    db.add(contest)
    db.flush()

    if payload.problems is not None:
        _validate_and_replace_contest_problems(
            db,
            scoped=scoped,
            contest=contest,
            items=payload.problems,
            testcases_dir=testcases_dir,
            now=now,
        )
    if payload.class_ids is not None:
        _validate_and_replace_target_classes(
            db,
            scoped=scoped,
            contest=contest,
            class_ids=payload.class_ids,
            teacher_class_ids=teacher_class_ids,
            now=now,
        )
    if payload.whitelist_user_ids is not None:
        _validate_and_replace_whitelist(
            db,
            scoped=scoped,
            contest=contest,
            user_ids=payload.whitelist_user_ids,
            now=now,
        )

    db.commit()
    loaded = _load_contest_with_relations(db, contest.id)
    assert loaded is not None
    return _build_teach_contest_detail(
        db,
        scoped,
        loaded,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def list_teach_contests(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    status_filter: ContestStatus | None = None,
    scoring_mode_filter: ScoringMode | None = None,
    class_id: int | None = None,
    now_utc: dt.datetime | None = None,
) -> TeachContestListResponse:
    now = _effective_now(now_utc)
    teacher_class_ids = _get_teacher_class_ids(db, scoped)
    if class_id is not None:
        get_authorized_teach_class(db, scoped, class_id)

    filters: list[Any] = [Contest.org_id == scoped.org_id]
    if status_filter is not None:
        filters.append(Contest.status == status_filter.value)
    if scoring_mode_filter is not None:
        filters.append(Contest.scoring_mode == scoring_mode_filter.value)
    if class_id is not None:
        filters.append(
            exists(
                select(ContestTargetClass.class_id).where(
                    ContestTargetClass.contest_id == Contest.id,
                    ContestTargetClass.class_id == class_id,
                )
            )
        )

    rows = (
        db.execute(
            select(Contest)
            .options(
                selectinload(Contest.creator),
                selectinload(Contest.problem_links)
                .selectinload(ContestProblem.problem)
                .selectinload(Problem.statements),
                selectinload(Contest.target_classes),
                selectinload(Contest.participants),
            )
            .where(*filters)
            .order_by(Contest.start_at.desc(), Contest.id.desc())
        )
        .scalars()
        .all()
    )

    items: list[TeachContestSummaryResponse] = []
    for contest in rows:
        if scoped.actor_user.role == Role.TEACHER:
            target_cids = {int(tc.class_id) for tc in contest.target_classes}
            if target_cids:
                if not (target_cids & teacher_class_ids):
                    continue
            elif contest.enrollment_mode == EnrollmentMode.CLASSES.value:
                if contest.created_by != scoped.actor_user.id or contest.status != ContestStatus.DRAFT.value:
                    continue
            else:
                if (
                    contest.created_by != scoped.actor_user.id
                    and not (
                        contest.enrollment_mode == EnrollmentMode.ORG_OPEN.value
                        and contest.status != ContestStatus.DRAFT.value
                    )
                ):
                    continue

        visible_student_ids = _restrict_student_ids_for_partial_teacher(
            db, scoped, contest, teacher_class_ids
        )
        target_cids_all = {int(tc.class_id) for tc in contest.target_classes}
        visible_class_ids = (
            teacher_class_ids
            if (
                scoped.actor_user.role == Role.TEACHER
                and target_cids_all
                and not target_cids_all.issubset(teacher_class_ids)
            )
            else None
        )
        items.append(
            _build_teach_contest_summary(
                contest,
                now=now,
                visible_class_ids=visible_class_ids,
                visible_student_ids=visible_student_ids,
            )
        )

    return TeachContestListResponse(items=items, total=len(items))


def get_teach_contest_detail(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=False
    )
    return _build_teach_contest_detail(
        db,
        scoped,
        contest,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def update_contest(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    payload: ContestUpdateRequest,
    redis_cache: Redis | None = None,
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=True, for_update=True
    )
    phase = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    fields = payload.model_fields_set
    post_end_allowed_fields = {"upsolving_enabled", "disclose_exam_rank_to_students"}
    if phase in (EffectiveContestPhase.ENDED, EffectiveContestPhase.FINALIZED):
        if not fields or (fields - post_end_allowed_fields):
            raise ApiError(
                409,
                "CONTEST_ALREADY_ENDED",
                "Ended or finalized contests only allow toggling upsolving_enabled or disclose_exam_rank_to_students",
            )
        disclose_changed = False
        if "upsolving_enabled" in fields and payload.upsolving_enabled is not None:
            contest.upsolving_enabled = bool(payload.upsolving_enabled)
        if (
            "disclose_exam_rank_to_students" in fields
            and payload.disclose_exam_rank_to_students is not None
        ):
            new_disclose = bool(payload.disclose_exam_rank_to_students)
            if new_disclose != bool(contest.disclose_exam_rank_to_students):
                contest.disclose_exam_rank_to_students = new_disclose
                contest.standings_version = int(contest.standings_version) + 1
                disclose_changed = True
        contest.updated_at = now
        db.commit()
        if disclose_changed and redis_cache is not None:
            from app.modules.profiles.cache import invalidate_profile_analytics_cache_many

            try:
                refresh_contest_standings_cache(db, redis_cache, contest.id)
            except Exception:
                logger.warning(
                    "failed to refresh contest standings cache after disclosure update",
                    extra={"contest_id": contest.id},
                )
            participant_uids = [
                int(uid)
                for uid in db.execute(
                    select(ContestParticipant.user_id).where(
                        ContestParticipant.contest_id == contest.id
                    )
                )
                .scalars()
                .all()
            ]
            try:
                invalidate_profile_analytics_cache_many(redis_cache, participant_uids)
            except Exception:
                logger.warning(
                    "failed to invalidate profile analytics cache after disclosure update",
                    extra={"contest_id": contest.id},
                )
        loaded = _load_contest_with_relations(db, contest.id)
        assert loaded is not None
        return _build_teach_contest_detail(
            db,
            scoped,
            loaded,
            teacher_class_ids=teacher_class_ids,
            now=now,
        )

    if phase == EffectiveContestPhase.RUNNING:
        locked_fields = {"scoring_mode", "start_at", "end_at", "enrollment_mode", "is_exam_mode"}
        if fields & locked_fields:
            raise ApiError(
                409,
                "CONTEST_ALREADY_STARTED",
                "Cannot change scoring_mode, enrollment_mode, start_at, end_at, or is_exam_mode after start; use /extend for end_at",
            )

    next_scoring = (
        payload.scoring_mode
        if "scoring_mode" in fields and payload.scoring_mode is not None
        else ScoringMode(contest.scoring_mode)
    )
    next_enrollment = (
        payload.enrollment_mode
        if "enrollment_mode" in fields and payload.enrollment_mode is not None
        else EnrollmentMode(contest.enrollment_mode)
    )
    next_start = (
        normalize_utc_naive(payload.start_at)
        if "start_at" in fields and payload.start_at is not None
        else contest.start_at
    )
    next_end = (
        normalize_utc_naive(payload.end_at)
        if "end_at" in fields and payload.end_at is not None
        else contest.end_at
    )
    next_freeze = (
        int(payload.freeze_minutes_before_end)
        if "freeze_minutes_before_end" in fields and payload.freeze_minutes_before_end is not None
        else int(contest.freeze_minutes_before_end)
    )
    next_exam = (
        bool(payload.is_exam_mode)
        if "is_exam_mode" in fields and payload.is_exam_mode is not None
        else bool(contest.is_exam_mode)
    )
    if "access_code" in fields:
        next_access_code = payload.access_code
    elif next_enrollment != EnrollmentMode.ORG_OPEN:
        next_access_code = None
    else:
        next_access_code = contest.access_code

    _validate_time_and_exam_invariants(
        start_at=next_start,
        end_at=next_end,
        freeze_minutes_before_end=next_freeze,
        enrollment_mode=next_enrollment,
        is_exam_mode=next_exam,
        access_code=next_access_code,
    )

    if "title" in fields:
        if payload.title is None:
            raise ApiError(422, "INVALID_TITLE", "Contest title cannot be null")
        contest.title = payload.title
    if "description" in fields:
        contest.description = payload.description
    was_exam = bool(contest.is_exam_mode)
    contest.scoring_mode = next_scoring.value
    contest.enrollment_mode = next_enrollment.value
    contest.access_code = next_access_code
    contest.start_at = next_start
    contest.end_at = next_end
    contest.freeze_minutes_before_end = next_freeze
    contest.is_exam_mode = next_exam
    if "upsolving_enabled" in fields and payload.upsolving_enabled is not None:
        contest.upsolving_enabled = bool(payload.upsolving_enabled)
    if next_exam:
        contest.hide_standings_from_students = True
    elif "hide_standings_from_students" in fields and payload.hide_standings_from_students is not None:
        contest.hide_standings_from_students = bool(payload.hide_standings_from_students)
    if (
        "disclose_exam_rank_to_students" in fields
        and payload.disclose_exam_rank_to_students is not None
    ):
        contest.disclose_exam_rank_to_students = bool(payload.disclose_exam_rank_to_students)
    if "lock_workspace_tree" in fields and payload.lock_workspace_tree is not None:
        contest.lock_workspace_tree = bool(payload.lock_workspace_tree)
    elif next_exam and not was_exam:
        contest.lock_workspace_tree = True
    if "single_device_lock" in fields and payload.single_device_lock is not None:
        contest.single_device_lock = bool(payload.single_device_lock)

    if contest.status == ContestStatus.SCHEDULED.value:
        if next_enrollment == EnrollmentMode.CLASSES:
            has_cls = (
                db.execute(
                    select(ContestTargetClass.class_id)
                    .where(ContestTargetClass.contest_id == contest.id)
                    .limit(1)
                    .with_for_update()
                ).scalar_one_or_none()
                is not None
            )
            if not has_cls:
                raise ApiError(
                    422,
                    "CONTEST_NO_TARGET_CLASSES",
                    "Scheduled class-targeted contest requires at least one target class",
                )
        elif next_enrollment == EnrollmentMode.WHITELIST:
            has_wl = (
                db.execute(
                    select(ContestParticipant.id)
                    .where(
                        ContestParticipant.contest_id == contest.id,
                        ContestParticipant.enrolled_via == EnrolledVia.WHITELIST.value,
                    )
                    .limit(1)
                    .with_for_update()
                ).scalar_one_or_none()
                is not None
            )
            if not has_wl:
                raise ApiError(
                    422,
                    "CONTEST_EMPTY_WHITELIST",
                    "Scheduled whitelist contest requires at least one whitelisted student",
                )

    contest.updated_at = now
    db.commit()
    loaded = _load_contest_with_relations(db, contest.id)
    assert loaded is not None
    return _build_teach_contest_detail(
        db,
        scoped,
        loaded,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def replace_contest_problems(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    items: Sequence[ContestProblemInput],
    testcases_dir: str | Path,
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=True, for_update=True
    )
    phase = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    has_pinned = (
        db.execute(
            select(ContestProblem.id)
            .where(
                ContestProblem.contest_id == contest.id,
                ContestProblem.pinned_at.is_not(None),
            )
            .limit(1)
            .with_for_update()
        ).scalar_one_or_none()
        is not None
    )
    if has_pinned or phase in (
        EffectiveContestPhase.RUNNING,
        EffectiveContestPhase.ENDED,
        EffectiveContestPhase.FINALIZED,
    ):
        raise ApiError(
            409,
            "CONTEST_PROBLEMS_LOCKED",
            "Contest problems cannot be modified once the contest has started or pinned",
        )

    _validate_and_replace_contest_problems(
        db,
        scoped=scoped,
        contest=contest,
        items=items,
        testcases_dir=testcases_dir,
        now=now,
    )
    contest.updated_at = now
    db.commit()
    loaded = _load_contest_with_relations(db, contest.id)
    assert loaded is not None
    return _build_teach_contest_detail(
        db,
        scoped,
        loaded,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def replace_contest_target_classes(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    class_ids: Sequence[int],
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=True, for_update=True
    )
    phase = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    if phase in (EffectiveContestPhase.ENDED, EffectiveContestPhase.FINALIZED):
        raise ApiError(409, "CONTEST_ALREADY_ENDED", "Ended or finalized contests cannot be edited")

    _validate_and_replace_target_classes(
        db,
        scoped=scoped,
        contest=contest,
        class_ids=class_ids,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )
    contest.updated_at = now
    db.commit()
    loaded = _load_contest_with_relations(db, contest.id)
    assert loaded is not None
    return _build_teach_contest_detail(
        db,
        scoped,
        loaded,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def replace_contest_whitelist(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    user_ids: Sequence[int],
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=True, for_update=True
    )
    phase = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    if phase in (EffectiveContestPhase.ENDED, EffectiveContestPhase.FINALIZED):
        raise ApiError(409, "CONTEST_ALREADY_ENDED", "Ended or finalized contests cannot be edited")

    _validate_and_replace_whitelist(
        db,
        scoped=scoped,
        contest=contest,
        user_ids=user_ids,
        now=now,
    )
    contest.updated_at = now
    db.commit()
    loaded = _load_contest_with_relations(db, contest.id)
    assert loaded is not None
    return _build_teach_contest_detail(
        db,
        scoped,
        loaded,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def publish_contest(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    testcases_dir: str | Path,
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=True, for_update=True
    )
    if contest.status == ContestStatus.SCHEDULED.value:
        return _build_teach_contest_detail(
            db,
            scoped,
            contest,
            teacher_class_ids=teacher_class_ids,
            now=now,
        )
    if contest.status != ContestStatus.DRAFT.value:
        raise ApiError(
            409,
            "CONTEST_NOT_DRAFT",
            f"Contest in status '{contest.status}' cannot be published",
        )

    _validate_time_and_exam_invariants(
        start_at=contest.start_at,
        end_at=contest.end_at,
        freeze_minutes_before_end=int(contest.freeze_minutes_before_end),
        enrollment_mode=EnrollmentMode(contest.enrollment_mode),
        is_exam_mode=bool(contest.is_exam_mode),
        access_code=contest.access_code,
    )

    locked_links = (
        db.execute(
            select(ContestProblem)
            .where(ContestProblem.contest_id == contest.id)
            .order_by(ContestProblem.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    if not locked_links:
        raise ApiError(
            422,
            "CONTEST_NO_PROBLEMS",
            "Contest must contain at least one problem with a valid Test Bundle before publishing",
        )

    locked_pids = sorted({int(link.problem_id) for link in locked_links})
    locked_problems = (
        db.execute(
            select(Problem)
            .where(Problem.id.in_(locked_pids))
            .order_by(Problem.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    problems_by_id = {p.id: p for p in locked_problems}
    for link in locked_links:
        prob = problems_by_id.get(link.problem_id)
        if prob is None or (prob.visibility != "platform_public" and prob.origin_org_id != scoped.org_id):
            raise ApiError(
                422,
                "PROBLEM_NOT_VISIBLE",
                f"Contest problem {link.label} is not available in this organization",
            )
        if prob.status == "archived":
            raise ApiError(
                422,
                "PROBLEM_ARCHIVED",
                f"Contest problem {link.label} ({prob.problem_code}) is archived",
            )
        if prob.visibility != "private" and prob.status != "published":
            raise ApiError(
                422,
                "PROBLEM_NOT_PUBLISHED",
                f"Contest problem {link.label} ({prob.problem_code}) must be published",
            )
        verify_active_test_bundle_for_publish(db, prob, testcases_dir=testcases_dir)

    if contest.enrollment_mode == EnrollmentMode.CLASSES.value:
        locked_class_ids = sorted(
            int(cid)
            for cid in db.execute(
                select(ContestTargetClass.class_id)
                .where(ContestTargetClass.contest_id == contest.id)
                .with_for_update()
            )
            .scalars()
            .all()
        )
        if not locked_class_ids:
            raise ApiError(
                422,
                "CONTEST_NO_TARGET_CLASSES",
                "Class-targeted contest must target at least one active class before publishing",
            )
        if scoped.actor_user.role == Role.TEACHER and not set(locked_class_ids).issubset(teacher_class_ids):
            raise ApiError(
                403,
                "FORBIDDEN",
                "You cannot publish a contest targeting classes you are not assigned to",
            )
        classes = (
            db.execute(
                select(Classroom)
                .where(
                    Classroom.org_id == scoped.org_id,
                    Classroom.id.in_(locked_class_ids),
                )
                .order_by(Classroom.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        if len(classes) != len(locked_class_ids) or any(
            c.status != ClassStatus.ACTIVE.value for c in classes
        ):
            raise ApiError(
                422,
                "CLASS_ARCHIVED",
                "All targeted classes must be active before publishing a contest",
            )
    elif contest.enrollment_mode == EnrollmentMode.WHITELIST.value:
        wl_user_ids = sorted(
            int(uid)
            for uid in db.execute(
                select(ContestParticipant.user_id)
                .where(
                    ContestParticipant.contest_id == contest.id,
                    ContestParticipant.enrolled_via == EnrolledVia.WHITELIST.value,
                )
                .with_for_update()
            )
            .scalars()
            .all()
        )
        if not wl_user_ids:
            raise ApiError(
                422,
                "CONTEST_EMPTY_WHITELIST",
                "Whitelist contest must include at least one active student before publishing",
            )
        active_wl_count = int(
            db.execute(
                select(func.count(User.id)).where(
                    User.org_id == scoped.org_id,
                    User.id.in_(wl_user_ids),
                    User.role == Role.STUDENT.value,
                    User.status == UserStatus.ACTIVE.value,
                )
            ).scalar_one()
        )
        if active_wl_count <= 0:
            raise ApiError(
                422,
                "CONTEST_EMPTY_WHITELIST",
                "Whitelist contest must include at least one active student before publishing",
            )

    if contest.is_exam_mode:
        contest.hide_standings_from_students = True
    contest.status = ContestStatus.SCHEDULED.value
    contest.updated_at = now
    db.commit()
    loaded = _load_contest_with_relations(db, contest.id)
    assert loaded is not None
    return _build_teach_contest_detail(
        db,
        scoped,
        loaded,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def extend_contest(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    payload: ContestExtendRequest,
    redis_cache: Redis | None = None,
    audit_recorder: AuditRecorder | None = None,
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=True, for_update=True
    )
    if contest.status in (ContestStatus.DRAFT.value, ContestStatus.FINALIZED.value):
        raise ApiError(
            409,
            "CONTEST_CANNOT_EXTEND",
            f"Contest in status '{contest.status}' cannot be extended",
        )

    previous_end_at = contest.end_at
    if payload.add_minutes is not None:
        target_end_at = previous_end_at + dt.timedelta(minutes=payload.add_minutes)
    else:
        assert payload.new_end_at is not None
        target_end_at = normalize_utc_naive(payload.new_end_at)

    if target_end_at <= previous_end_at:
        raise ApiError(
            422,
            "INVALID_TIME_WINDOW",
            "Extended end_at must be strictly later than current end_at",
        )

    delta_minutes = round((target_end_at - previous_end_at).total_seconds() / 60.0, 2)
    contest.end_at = target_end_at
    if contest.status == ContestStatus.ENDED.value and target_end_at > now:
        contest.status = ContestStatus.RUNNING.value if now >= contest.start_at else ContestStatus.SCHEDULED.value
    contest.standings_version = int(contest.standings_version) + 1
    contest.updated_at = now
    db.flush()

    if contest.scoring_mode == ScoringMode.CF.value or int(contest.freeze_minutes_before_end) > 0:
        from app.modules.contests.aggregation import refresh_contest_participant_score

        participant_user_ids = (
            db.execute(
                select(ContestParticipant.user_id)
                .where(ContestParticipant.contest_id == contest.id)
                .order_by(ContestParticipant.id.asc())
            )
            .scalars()
            .all()
        )
        for p_uid in participant_user_ids:
            refresh_contest_participant_score(
                db,
                contest_id=contest.id,
                user_id=int(p_uid),
                now=now,
                bump_standings_version=False,
            )

    audit_event = _build_org_audit_event(
        scoped,
        native_event_type="contest.extended",
        resource_type="contest",
        resource_id=contest.id,
        action="extend_contest",
        metadata={
            "contest_id": contest.id,
            "previous_end_at": f"{previous_end_at.isoformat()}Z",
            "new_end_at": f"{target_end_at.isoformat()}Z",
            "delta_minutes": delta_minutes,
            "reason": payload.reason,
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    if redis_cache is not None:
        refresh_contest_standings_cache(db, redis_cache, contest.id)

    loaded = _load_contest_with_relations(db, contest.id)
    assert loaded is not None
    return _build_teach_contest_detail(
        db,
        scoped,
        loaded,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def unfreeze_contest(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    redis_cache: Redis | None = None,
    audit_recorder: AuditRecorder | None = None,
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=True, for_update=True
    )
    if contest.status == ContestStatus.DRAFT.value:
        raise ApiError(
            409,
            "CONTEST_NOT_STARTED",
            "Draft contests cannot be unfrozen",
        )

    was_unfrozen = contest.unfrozen_at is not None
    if not was_unfrozen:
        contest.unfrozen_at = now
        contest.standings_version = int(contest.standings_version) + 1
        contest.updated_at = now

    audit_event = _build_org_audit_event(
        scoped,
        native_event_type="contest.unfrozen",
        resource_type="contest",
        resource_id=contest.id,
        action="unfreeze_contest",
        metadata={
            "contest_id": contest.id,
            "already_unfrozen": was_unfrozen,
            "unfrozen_at": f"{contest.unfrozen_at.isoformat()}Z" if contest.unfrozen_at else None,
            "standings_version": int(contest.standings_version),
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    if redis_cache is not None:
        refresh_contest_standings_cache(db, redis_cache, contest.id)

    loaded = _load_contest_with_relations(db, contest.id)
    assert loaded is not None
    return _build_teach_contest_detail(
        db,
        scoped,
        loaded,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def get_contest_standings(
    db: Session,
    *,
    ctx: AuthContext,
    contest_id: int,
    redis_cache: Redis | None,
    requested_view: Literal["live", "frozen"] | None = None,
    if_none_match: str | None = None,
    now_utc: dt.datetime | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    now = _effective_now(now_utc)
    org_id = ctx.effective_org_id
    if org_id is None:
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    contest = db.execute(
        select(Contest)
        .options(selectinload(Contest.target_classes))
        .where(Contest.id == contest_id)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if contest is None or contest.org_id != org_id:
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    if contest.status == ContestStatus.DRAFT.value:
        if ctx.actor_user.role == Role.STUDENT:
            raise ApiError(404, "NOT_FOUND", "Contest not found")

    is_enrolled, _enrolled_via, _participant = _resolve_student_enrollment(
        db, ctx=ctx, contest=contest
    )
    if ctx.actor_user.role == Role.TEACHER and not is_enrolled:
        raise ApiError(403, "FORBIDDEN", "You are not authorized to access this contest")
    if ctx.actor_user.role == Role.STUDENT:
        if not is_enrolled and contest.enrollment_mode != EnrollmentMode.ORG_OPEN.value:
            raise ApiError(404, "NOT_FOUND", "Contest not found")

        phase = derive_effective_contest_phase(
            status=contest.status,
            start_at=contest.start_at,
            end_at=contest.end_at,
            now_utc=now,
        )
        disclosed_post_exam = (
            bool(contest.disclose_exam_rank_to_students)
            and phase in (EffectiveContestPhase.ENDED, EffectiveContestPhase.FINALIZED)
        )
        if (bool(contest.hide_standings_from_students) or bool(contest.is_exam_mode)) and not disclosed_post_exam:
            raise ApiError(
                403,
                "EXAM_STANDINGS_HIDDEN",
                "Standings are hidden for students in this contest",
            )

    if ctx.actor_user.role != Role.STUDENT:
        view_scope: StandingsViewScope = "frozen" if requested_view == "frozen" else "live"
    elif should_mask_oi_submission(contest, actor_role=ctx.actor_user.role, now_utc=now):
        view_scope = "oi_blind"
    elif is_scoreboard_frozen(
        status=contest.status,
        end_at=contest.end_at,
        freeze_minutes_before_end=int(contest.freeze_minutes_before_end),
        unfrozen_at=contest.unfrozen_at,
        now_utc=now,
    ):
        view_scope = "frozen"
    else:
        view_scope = "live"

    etag = format_standings_etag(int(contest.standings_version), view_scope)
    if etag_matches_if_none_match(etag, if_none_match):
        return True, etag, None

    payload = read_or_rebuild_standings_payload(
        db,
        redis_cache,
        contest=contest,
        view_scope=view_scope,
        now=now,
    )
    return False, etag, payload


def post_contest_announcement(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    payload: ContestAnnouncementCreateRequest,
    now_utc: dt.datetime | None = None,
) -> TeachContestDetailResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=True, for_update=True
    )
    if contest.status == ContestStatus.FINALIZED.value:
        raise ApiError(
            409,
            "CONTEST_FINALIZED",
            "Cannot post announcements to a finalized contest",
        )

    existing = list(contest.announcements_json or [])
    existing.append(
        {
            "id": str(uuid.uuid4()),
            "author_user_id": scoped.actor_user.id,
            "author_name": scoped.actor_user.display_name or scoped.actor_user.username,
            "content": payload.content,
            "created_at": f"{now.isoformat()}Z",
        }
    )
    contest.announcements_json = existing
    contest.updated_at = now
    db.commit()

    loaded = _load_contest_with_relations(db, contest.id)
    assert loaded is not None
    return _build_teach_contest_detail(
        db,
        scoped,
        loaded,
        teacher_class_ids=teacher_class_ids,
        now=now,
    )


def list_teach_contest_submissions(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    label: str | None = None,
    user_id: int | None = None,
    verdict: str | None = None,
    context_type: Literal["contest", "upsolving", "all"] = "contest",
    page: int = 1,
    page_size: int = 50,
) -> ContestSubmissionListResponse:
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=False
    )
    visible_student_ids = _restrict_student_ids_for_partial_teacher(
        db, scoped, contest, teacher_class_ids
    )

    label_by_problem_id = {link.problem_id: link.label for link in contest.problem_links}
    problem_id_by_label = {link.label.upper(): link.problem_id for link in contest.problem_links}

    context_filter = (
        Submission.context_type.in_(("contest", "upsolving"))
        if context_type == "all"
        else Submission.context_type == context_type
    )
    filters: list[Any] = [
        context_filter,
        Submission.context_id == contest.id,
        Submission.org_id == contest.org_id,
    ]
    if label is not None:
        normalized_label = label.strip().upper()
        pid = problem_id_by_label.get(normalized_label)
        if pid is None:
            return ContestSubmissionListResponse(
                items=[],
                total=0,
                page=page,
                page_size=page_size,
                blind_masked=False,
            )
        filters.append(Submission.problem_id == pid)
    if user_id is not None:
        if visible_student_ids is not None and user_id not in visible_student_ids:
            return ContestSubmissionListResponse(
                items=[],
                total=0,
                page=page,
                page_size=page_size,
                blind_masked=False,
            )
        filters.append(Submission.user_id == user_id)
    elif visible_student_ids is not None:
        if not visible_student_ids:
            return ContestSubmissionListResponse(
                items=[],
                total=0,
                page=page,
                page_size=page_size,
                blind_masked=False,
            )
        filters.append(Submission.user_id.in_(visible_student_ids))
    if verdict is not None:
        filters.append(Submission.verdict == verdict.strip().upper())

    total = int(db.execute(select(func.count(Submission.id)).where(*filters)).scalar_one())
    offset = (page - 1) * page_size
    rows = (
        db.execute(
            select(Submission)
            .options(selectinload(Submission.user), selectinload(Submission.problem))
            .where(*filters)
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        .scalars()
        .all()
    )

    items = [
        ContestSubmissionItemResponse(
            **submission_to_summary(row, blind_masked=False).model_dump(),
            label=label_by_problem_id.get(row.problem_id),
        )
        for row in rows
    ]
    return ContestSubmissionListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        blind_masked=False,
    )


def _resolve_student_enrollment(
    db: Session,
    *,
    ctx: AuthContext,
    contest: Contest,
) -> tuple[bool, EnrolledVia | None, ContestParticipant | None]:
    participant = db.execute(
        select(ContestParticipant).where(
            ContestParticipant.contest_id == contest.id,
            ContestParticipant.user_id == ctx.actor_user.id,
        )
    ).scalar_one_or_none()

    if ctx.actor_user.role in (Role.ORG_ADMIN, Role.SUPER_ADMIN):
        return True, (EnrolledVia(participant.enrolled_via) if participant else EnrolledVia.SELF), participant

    if ctx.actor_user.role == Role.TEACHER:
        target_class_ids = {int(tc.class_id) for tc in contest.target_classes}
        if target_class_ids:
            teacher_cids = set(
                int(cid)
                for cid in db.execute(
                    select(ClassTeacher.class_id).where(
                        ClassTeacher.org_id == contest.org_id,
                        ClassTeacher.teacher_id == ctx.actor_user.id,
                    )
                )
                .scalars()
                .all()
            )
            allowed = bool(target_class_ids & teacher_cids)
        else:
            allowed = contest.created_by == ctx.actor_user.id or (
                contest.enrollment_mode == EnrollmentMode.ORG_OPEN.value
                and contest.status != ContestStatus.DRAFT.value
            )
        return (
            allowed,
            (EnrolledVia(participant.enrolled_via) if participant else EnrolledVia.SELF)
            if allowed
            else None,
            participant,
        )

    if contest.enrollment_mode == EnrollmentMode.WHITELIST.value:
        if participant is not None:
            return True, EnrolledVia(participant.enrolled_via), participant
        return False, None, None

    if contest.enrollment_mode == EnrollmentMode.CLASSES.value:
        target_class_ids = {int(tc.class_id) for tc in contest.target_classes}
        if target_class_ids and ctx.actor_user.org_id is not None:
            student_cids = _student_enrolled_class_ids(
                db, org_id=ctx.actor_user.org_id, student_id=ctx.actor_user.id
            )
            if target_class_ids & student_cids:
                return True, (
                    EnrolledVia(participant.enrolled_via)
                    if participant is not None
                    else EnrolledVia.CLASS
                ), participant
        if participant is not None and participant.enrolled_via == EnrolledVia.WHITELIST.value:
            return True, EnrolledVia.WHITELIST, participant
        return False, None, participant

    # org_open
    if participant is not None:
        return True, EnrolledVia(participant.enrolled_via), participant
    return False, None, None


def _ensure_contest_problems_pinned(
    db: Session,
    contest: Contest,
    *,
    testcases_dir: str | Path,
    now: dt.datetime,
) -> None:
    if now < contest.start_at:
        return

    unpinned_problem_ids = sorted(
        {
            int(pid)
            for pid in db.execute(
                select(ContestProblem.problem_id).where(
                    ContestProblem.contest_id == contest.id,
                    ContestProblem.pinned_at.is_(None),
                )
            )
            .scalars()
            .all()
        }
    )
    if not unpinned_problem_ids:
        return

    locked_problems = (
        db.execute(
            select(Problem)
            .where(Problem.id.in_(unpinned_problem_ids))
            .order_by(Problem.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    problems_by_id = {p.id: p for p in locked_problems}

    locked_links = (
        db.execute(
            select(ContestProblem)
            .where(ContestProblem.contest_id == contest.id)
            .order_by(ContestProblem.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    to_pin = [link for link in locked_links if link.pinned_at is None]
    if not to_pin:
        db.rollback()
        return

    extra_problem_ids = sorted(
        {int(link.problem_id) for link in to_pin if link.problem_id not in problems_by_id}
    )
    if extra_problem_ids:
        extra_problems = (
            db.execute(
                select(Problem)
                .where(Problem.id.in_(extra_problem_ids))
                .order_by(Problem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        for p in extra_problems:
            problems_by_id[p.id] = p

    for link in to_pin:
        prob = problems_by_id.get(link.problem_id)
        if prob is None:
            db.rollback()
            raise ApiError(404, "PROBLEM_NOT_FOUND", "Contest problem not found")
        bundle = verify_active_test_bundle_for_publish(db, prob, testcases_dir=testcases_dir)
        link.pinned_bundle_id = bundle.bundle_id
        link.pinned_bundle_version = bundle.version
        link.pinned_time_limit_ms = prob.time_limit_ms
        link.pinned_memory_limit_kb = prob.memory_limit_kb
        link.pinned_at = now
        link.updated_at = now

    db.commit()


def _resolve_pinned_bundle_for_submission(
    db: Session,
    cp: ContestProblem,
) -> TestBundle:
    if cp.pinned_bundle_id is None or cp.pinned_bundle_version is None:
        raise ApiError(
            500,
            "CONTEST_BUNDLE_NOT_PINNED",
            "Contest problem test bundle is not pinned",
        )
    bundle = db.execute(
        select(TestBundle).where(
            TestBundle.bundle_id == cp.pinned_bundle_id,
            TestBundle.version == cp.pinned_bundle_version,
        )
    ).scalar_one_or_none()
    if bundle is None:
        raise ApiError(
            422,
            "TEST_BUNDLE_REQUIRED",
            "Pinned test bundle metadata is missing",
        )
    return bundle


def _build_student_contest_summary(
    contest: Contest,
    *,
    is_enrolled: bool,
    enrolled_via: EnrolledVia | None,
    participant: ContestParticipant | None,
    now: dt.datetime,
) -> StudentContestSummaryResponse:
    effective_status = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    return StudentContestSummaryResponse(
        id=contest.id,
        org_id=contest.org_id,
        title=contest.title,
        description=contest.description,
        scoring_mode=ScoringMode(contest.scoring_mode),
        enrollment_mode=EnrollmentMode(contest.enrollment_mode),
        requires_access_code=bool(contest.access_code),
        status=ContestStatus(contest.status),
        effective_status=effective_status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        freeze_minutes_before_end=int(contest.freeze_minutes_before_end),
        upsolving_enabled=bool(contest.upsolving_enabled),
        is_exam_mode=bool(contest.is_exam_mode),
        hide_standings_from_students=bool(contest.hide_standings_from_students),
        disclose_exam_rank_to_students=bool(contest.disclose_exam_rank_to_students),
        lock_workspace_tree=bool(contest.lock_workspace_tree),
        single_device_lock=bool(contest.single_device_lock),
        problem_count=len(contest.problem_links),
        is_enrolled=is_enrolled,
        enrolled_via=enrolled_via,
        participation_status=(
            ParticipationStatus(participant.participation_status)
            if participant is not None
            else None
        ),
        server_time_utc=now,
    )


def _build_student_contest_detail(
    ctx: AuthContext,
    contest: Contest,
    *,
    is_enrolled: bool,
    enrolled_via: EnrolledVia | None,
    participant: ContestParticipant | None,
    now: dt.datetime,
) -> StudentContestDetailResponse:
    summary = _build_student_contest_summary(
        contest,
        is_enrolled=is_enrolled,
        enrolled_via=enrolled_via,
        participant=participant,
        now=now,
    )
    blind_masked = should_mask_oi_submission(
        contest,
        actor_role=ctx.actor_user.role,
        now_utc=now,
    )

    my_states = dict(participant.problem_states_json or {}) if participant is not None else {}
    problems_out: list[StudentContestProblemSummary] = []
    if is_enrolled and now >= contest.start_at:
        ordered_links = sorted(contest.problem_links, key=lambda link: (link.sort_order, link.id))
        for link in ordered_links:
            pstate = my_states.get(link.label) if isinstance(my_states, dict) else None
            attempts = int(pstate.get("total_attempts", 0)) if isinstance(pstate, dict) else 0
            if blind_masked:
                problems_out.append(
                    StudentContestProblemSummary(
                        label=link.label,
                        sort_order=link.sort_order,
                        title=_problem_primary_title(link.problem),
                        difficulty=cast(ProblemDifficulty, link.problem.difficulty),
                        max_score=link.max_score,
                        wrong_penalty=link.wrong_penalty,
                        my_score=None,
                        my_solved=None,
                        my_attempts=attempts,
                        my_wrong_attempts=None,
                        my_last_verdict=None,
                        blind_masked=True,
                    )
                )
            else:
                problems_out.append(
                    StudentContestProblemSummary(
                        label=link.label,
                        sort_order=link.sort_order,
                        title=_problem_primary_title(link.problem),
                        difficulty=cast(ProblemDifficulty, link.problem.difficulty),
                        max_score=link.max_score,
                        wrong_penalty=link.wrong_penalty,
                        my_score=int(pstate.get("score", 0)) if isinstance(pstate, dict) else 0,
                        my_solved=bool(pstate.get("solved", False)) if isinstance(pstate, dict) else False,
                        my_attempts=attempts,
                        my_wrong_attempts=(
                            int(pstate.get("wrong_attempts", 0)) if isinstance(pstate, dict) else 0
                        ),
                        my_last_verdict=(
                            str(pstate["last_verdict"])
                            if isinstance(pstate, dict) and pstate.get("last_verdict") is not None
                            else None
                        ),
                        blind_masked=False,
                    )
                )

    my_participant: StudentContestParticipantSummary | None = None
    if participant is not None:
        if blind_masked:
            masked_states = {
                lbl: {
                    "label": lbl,
                    "total_attempts": int(st.get("total_attempts", 0)),
                    "blind_masked": True,
                }
                for lbl, st in my_states.items()
                if isinstance(st, dict)
            }
            my_participant = StudentContestParticipantSummary(
                enrolled_via=EnrolledVia(participant.enrolled_via),
                participation_status=ParticipationStatus(participant.participation_status),
                submission_count=int(participant.submission_count),
                score=None,
                solved_count=None,
                penalty=None,
                last_effective_at=None,
                blind_masked=True,
                problem_states=masked_states,
            )
        else:
            my_participant = StudentContestParticipantSummary(
                enrolled_via=EnrolledVia(participant.enrolled_via),
                participation_status=ParticipationStatus(participant.participation_status),
                submission_count=int(participant.submission_count),
                score=int(participant.score),
                solved_count=int(participant.solved_count),
                penalty=int(participant.penalty),
                last_effective_at=participant.last_effective_at,
                blind_masked=False,
                problem_states=my_states,
            )

    return StudentContestDetailResponse(
        **summary.model_dump(),
        announcements=_parse_announcements(contest.announcements_json),
        problems=problems_out,
        my_participant=my_participant,
    )


def list_student_contests(
    db: Session,
    *,
    ctx: AuthContext,
    now_utc: dt.datetime | None = None,
) -> StudentContestListResponse:
    now = _effective_now(now_utc)
    org_id = ctx.effective_org_id
    if org_id is None:
        return StudentContestListResponse(items=[], total=0)

    contests = (
        db.execute(
            select(Contest)
            .options(
                selectinload(Contest.problem_links),
                selectinload(Contest.target_classes),
            )
            .where(
                Contest.org_id == org_id,
                Contest.status != ContestStatus.DRAFT.value,
            )
            .order_by(Contest.start_at.desc(), Contest.id.desc())
        )
        .scalars()
        .all()
    )
    if not contests:
        return StudentContestListResponse(items=[], total=0)

    contest_ids = [c.id for c in contests]
    participant_rows = (
        db.execute(
            select(ContestParticipant).where(
                ContestParticipant.contest_id.in_(contest_ids),
                ContestParticipant.user_id == ctx.actor_user.id,
            )
        )
        .scalars()
        .all()
    )
    participants_by_cid = {row.contest_id: row for row in participant_rows}
    student_cids = (
        _student_enrolled_class_ids(db, org_id=org_id, student_id=ctx.actor_user.id)
        if ctx.actor_user.role == Role.STUDENT
        else set()
    )

    teacher_cids = (
        set(
            int(cid)
            for cid in db.execute(
                select(ClassTeacher.class_id).where(
                    ClassTeacher.org_id == org_id,
                    ClassTeacher.teacher_id == ctx.actor_user.id,
                )
            )
            .scalars()
            .all()
        )
        if ctx.actor_user.role == Role.TEACHER
        else set()
    )

    items: list[StudentContestSummaryResponse] = []
    for contest in contests:
        part = participants_by_cid.get(contest.id)
        if ctx.actor_user.role == Role.STUDENT:
            if contest.enrollment_mode == EnrollmentMode.WHITELIST.value:
                if part is None:
                    continue
                is_enrolled = True
                enrolled_via = EnrolledVia(part.enrolled_via)
            elif contest.enrollment_mode == EnrollmentMode.CLASSES.value:
                target_cids = {int(tc.class_id) for tc in contest.target_classes}
                if target_cids & student_cids:
                    is_enrolled = True
                    enrolled_via = (
                        EnrolledVia(part.enrolled_via)
                        if part is not None
                        else EnrolledVia.CLASS
                    )
                elif part is not None and part.enrolled_via == EnrolledVia.WHITELIST.value:
                    is_enrolled = True
                    enrolled_via = EnrolledVia.WHITELIST
                else:
                    continue
            else:
                is_enrolled = part is not None
                enrolled_via = EnrolledVia(part.enrolled_via) if part is not None else None
        elif ctx.actor_user.role == Role.TEACHER:
            target_cids = {int(tc.class_id) for tc in contest.target_classes}
            if target_cids:
                if not (target_cids & teacher_cids):
                    continue
            elif contest.created_by != ctx.actor_user.id and (
                contest.enrollment_mode != EnrollmentMode.ORG_OPEN.value
            ):
                continue
            is_enrolled = True
            enrolled_via = EnrolledVia(part.enrolled_via) if part is not None else EnrolledVia.SELF
        else:
            is_enrolled = True
            enrolled_via = EnrolledVia(part.enrolled_via) if part is not None else EnrolledVia.SELF

        items.append(
            _build_student_contest_summary(
                contest,
                is_enrolled=is_enrolled,
                enrolled_via=enrolled_via,
                participant=part,
                now=now,
            )
        )

    return StudentContestListResponse(items=items, total=len(items))


def get_student_contest_detail(
    db: Session,
    *,
    ctx: AuthContext,
    contest_id: int,
    redis_cache: Redis | None = None,
    audit_recorder: AuditRecorder | None = None,
    client_ip: str | None = None,
    now_utc: dt.datetime | None = None,
) -> StudentContestDetailResponse:
    now = _effective_now(now_utc)
    org_id = ctx.effective_org_id
    if org_id is None:
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    contest = _load_contest_with_relations(db, contest_id)
    if (
        contest is None
        or contest.org_id != org_id
        or contest.status == ContestStatus.DRAFT.value
    ):
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    is_enrolled, enrolled_via, participant = _resolve_student_enrollment(
        db, ctx=ctx, contest=contest
    )
    if ctx.actor_user.role == Role.TEACHER and not is_enrolled:
        raise ApiError(403, "FORBIDDEN", "You are not authorized to access this contest")
    if (
        ctx.actor_user.role == Role.STUDENT
        and not is_enrolled
        and contest.enrollment_mode != EnrollmentMode.ORG_OPEN.value
    ):
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    if is_enrolled and ctx.actor_user.role == Role.STUDENT and contest.is_exam_mode and contest.single_device_lock:
        bind_result = ensure_student_exam_session_bound(
            db,
            redis_cache=redis_cache,
            ctx=ctx,
            contest=contest,
            enrolled_via=enrolled_via or EnrolledVia.CLASS,
            client_ip=client_ip,
            now_utc=now,
            audit_recorder=audit_recorder,
        )
        if bind_result.session_bound:
            contest = _load_contest_with_relations(db, contest_id)
            assert contest is not None
            is_enrolled, enrolled_via, participant = _resolve_student_enrollment(
                db, ctx=ctx, contest=contest
            )

    return _build_student_contest_detail(
        ctx,
        contest,
        is_enrolled=is_enrolled,
        enrolled_via=enrolled_via,
        participant=participant,
        now=now,
    )


def register_for_contest(
    db: Session,
    *,
    ctx: AuthContext,
    contest_id: int,
    payload: ContestRegisterRequest,
    now_utc: dt.datetime | None = None,
) -> StudentContestDetailResponse:
    now = _effective_now(now_utc)
    org_id = ctx.effective_org_id
    if org_id is None:
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    contest = _load_contest_with_relations(db, contest_id, for_update=True)
    if (
        contest is None
        or contest.org_id != org_id
        or contest.status == ContestStatus.DRAFT.value
    ):
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    if contest.is_exam_mode:
        raise ApiError(
            403,
            "EXAM_MODE_REGISTRATION_DISABLED",
            "Self-registration is not allowed for Exam Mode contests",
        )
    if contest.enrollment_mode != EnrollmentMode.ORG_OPEN.value:
        raise ApiError(
            403,
            "SELF_REGISTRATION_NOT_ALLOWED",
            "Self-registration is only available for open organization contests",
        )

    phase = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    if phase in (EffectiveContestPhase.ENDED, EffectiveContestPhase.FINALIZED):
        raise ApiError(
            409,
            "CONTEST_ALREADY_ENDED",
            "Registration is closed because this contest has ended",
        )

    existing = db.execute(
        select(ContestParticipant)
        .where(
            ContestParticipant.contest_id == contest.id,
            ContestParticipant.user_id == ctx.actor_user.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()

    if existing is None:
        if contest.access_code:
            provided = (payload.access_code or "").strip()
            if not provided or not secrets.compare_digest(
                provided.encode("utf-8"), contest.access_code.encode("utf-8")
            ):
                raise ApiError(403, "INVALID_ACCESS_CODE", "Invalid contest access code")

        participant = ContestParticipant(
            contest_id=contest.id,
            org_id=contest.org_id,
            user_id=ctx.actor_user.id,
            enrolled_via=EnrolledVia.SELF.value,
            participation_status=ParticipationStatus.ENROLLED.value,
            joined_at=now,
            updated_at=now,
        )
        db.add(participant)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.execute(
                select(ContestParticipant).where(
                    ContestParticipant.contest_id == contest.id,
                    ContestParticipant.user_id == ctx.actor_user.id,
                )
            ).scalar_one()
        else:
            existing = participant
    else:
        db.commit()

    reloaded = _load_contest_with_relations(db, contest.id)
    assert reloaded is not None
    return _build_student_contest_detail(
        ctx,
        reloaded,
        is_enrolled=True,
        enrolled_via=EnrolledVia(existing.enrolled_via),
        participant=existing,
        now=now,
    )


def get_student_contest_problem(
    db: Session,
    *,
    ctx: AuthContext,
    contest_id: int,
    label: str,
    testcases_dir: str | Path,
    redis_cache: Redis | None = None,
    audit_recorder: AuditRecorder | None = None,
    client_ip: str | None = None,
    now_utc: dt.datetime | None = None,
) -> ContestProblemDetailResponse:
    now = _effective_now(now_utc)
    org_id = ctx.effective_org_id
    if org_id is None:
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    contest = _load_contest_with_relations(db, contest_id)
    if (
        contest is None
        or contest.org_id != org_id
        or contest.status == ContestStatus.DRAFT.value
    ):
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    is_enrolled, enrolled_via, _participant = _resolve_student_enrollment(
        db, ctx=ctx, contest=contest
    )
    if not is_enrolled:
        if ctx.actor_user.role == Role.TEACHER:
            raise ApiError(403, "FORBIDDEN", "You are not authorized to access this contest")
        if contest.enrollment_mode == EnrollmentMode.ORG_OPEN.value:
            raise ApiError(
                403,
                "CONTEST_REGISTRATION_REQUIRED",
                "You must register for this contest before viewing its problems",
            )
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    if now < contest.start_at and ctx.actor_user.role == Role.STUDENT:
        raise ApiError(
            403,
            "CONTEST_NOT_STARTED",
            "Contest problems unlock when the contest starts",
        )

    if ctx.actor_user.role == Role.STUDENT and contest.is_exam_mode and contest.single_device_lock:
        ensure_student_exam_session_bound(
            db,
            redis_cache=redis_cache,
            ctx=ctx,
            contest=contest,
            enrolled_via=enrolled_via or EnrolledVia.CLASS,
            client_ip=client_ip,
            now_utc=now,
            audit_recorder=audit_recorder,
        )
        contest = _load_contest_with_relations(db, contest_id)
        assert contest is not None

    normalized_label = label.strip().upper()
    if now >= contest.start_at:
        _ensure_contest_problems_pinned(db, contest, testcases_dir=testcases_dir, now=now)
        contest = _load_contest_with_relations(db, contest_id)
        assert contest is not None

    ordered_links = sorted(contest.problem_links, key=lambda link: (link.sort_order, link.id))
    target_link = next((link for link in ordered_links if link.label.upper() == normalized_label), None)
    if target_link is None:
        raise ApiError(404, "NOT_FOUND", "Contest problem not found")

    problem = db.execute(
        select(Problem)
        .options(
            selectinload(Problem.statements),
            selectinload(Problem.tag_links).selectinload(ProblemTopicTag.tag),
            selectinload(Problem.active_test_bundle).selectinload(TestBundle.verifier),
        )
        .where(Problem.id == target_link.problem_id)
    ).scalar_one_or_none()
    if problem is None:
        raise ApiError(404, "NOT_FOUND", "Contest problem not found")

    detail = problem_to_detail(problem, user_status="unattempted")
    effective_time_ms = (
        target_link.pinned_time_limit_ms
        if target_link.pinned_time_limit_ms is not None
        else problem.time_limit_ms
    )
    effective_mem_kb = (
        target_link.pinned_memory_limit_kb
        if target_link.pinned_memory_limit_kb is not None
        else problem.memory_limit_kb
    )
    eff_raw = compute_all_effective_limits(
        time_limit_ms=effective_time_ms,
        memory_limit_kb=effective_mem_kb,
        strict_limits=bool(problem.strict_limits),
        language_limit_overrides=problem.language_limit_overrides_json,
    )
    eff_limits = {
        lang: EffectiveLimitResponse(
            time_limit_ms=vals["time_limit_ms"],
            memory_limit_kb=vals["memory_limit_kb"],
        )
        for lang, vals in eff_raw.items()
    }
    phase = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    detail_updates: dict[str, Any] = {
        "time_limit_ms": effective_time_ms,
        "memory_limit_kb": effective_mem_kb,
        "effective_limits": eff_limits,
        "user_status": "unattempted",
    }
    if phase == EffectiveContestPhase.RUNNING and ctx.actor_user.role == Role.STUDENT:
        detail_updates["submission_count"] = 0
        detail_updates["accepted_count"] = 0
    sanitized_detail = detail.model_copy(update=detail_updates)

    nav_items = [
        ContestProblemNavItem(
            label=link.label,
            title=_problem_primary_title(link.problem),
            max_score=link.max_score,
        )
        for link in ordered_links
    ]

    return ContestProblemDetailResponse(
        contest_id=contest.id,
        contest_title=contest.title,
        scoring_mode=ScoringMode(contest.scoring_mode),
        effective_status=phase,
        start_at=contest.start_at,
        end_at=contest.end_at,
        server_time_utc=now,
        is_exam_mode=bool(contest.is_exam_mode),
        hide_standings_from_students=bool(contest.hide_standings_from_students),
        disclose_exam_rank_to_students=bool(contest.disclose_exam_rank_to_students),
        lock_workspace_tree=bool(contest.lock_workspace_tree),
        single_device_lock=bool(contest.single_device_lock),
        oi_blind_active=should_mask_oi_submission(
            contest, actor_role=ctx.actor_user.role, now_utc=now
        ),
        upsolving_enabled=bool(contest.upsolving_enabled),
        label=target_link.label,
        sort_order=target_link.sort_order,
        max_score=target_link.max_score,
        wrong_penalty=target_link.wrong_penalty,
        pinned_bundle_id=target_link.pinned_bundle_id,
        pinned_bundle_version=target_link.pinned_bundle_version,
        pinned_time_limit_ms=target_link.pinned_time_limit_ms,
        pinned_memory_limit_kb=target_link.pinned_memory_limit_kb,
        pinned_at=target_link.pinned_at,
        problem=sanitized_detail,
        problem_nav=nav_items,
    )


def _upsert_active_participant(
    db: Session,
    *,
    contest_id: int,
    org_id: int,
    user_id: int,
    enrolled_via: EnrolledVia,
    now: dt.datetime,
) -> None:
    if is_mysql_session(db):
        stmt = mysql_insert(ContestParticipant).values(
            contest_id=contest_id,
            org_id=org_id,
            user_id=user_id,
            enrolled_via=enrolled_via.value,
            participation_status=ParticipationStatus.ACTIVE.value,
            joined_at=now,
            updated_at=now,
        )
        db.execute(
            stmt.on_duplicate_key_update(
                participation_status=ParticipationStatus.ACTIVE.value,
                updated_at=now,
            )
        )
        return

    existing = db.execute(
        select(ContestParticipant).where(
            ContestParticipant.contest_id == contest_id,
            ContestParticipant.user_id == user_id,
        )
    ).scalar_one_or_none()
    if existing is None:
        db.add(
            ContestParticipant(
                contest_id=contest_id,
                org_id=org_id,
                user_id=user_id,
                enrolled_via=enrolled_via.value,
                participation_status=ParticipationStatus.ACTIVE.value,
                joined_at=now,
                updated_at=now,
            )
        )
    else:
        existing.participation_status = ParticipationStatus.ACTIVE.value
        existing.updated_at = now


def create_contest_submission(
    db: Session,
    *,
    ctx: AuthContext,
    contest_id: int,
    label: str,
    payload: SubmissionCreateRequest,
    redis_cache: Redis,
    redis_mq: Redis,
    settings: Settings,
    audit_recorder: AuditRecorder | None = None,
    client_ip: str | None = None,
    now_utc: dt.datetime | None = None,
) -> SubmissionSummaryResponse:
    try:
        language = normalize_submission_language(payload.language)
        validate_submission_source_code(payload.source_code)
    except SubmissionValidationError as exc:
        raise ApiError(exc.status_code, exc.code, exc.detail) from exc

    now = (
        normalize_utc_naive(now_utc)
        if now_utc is not None
        else get_clock_now(redis_cache=redis_cache, settings=settings)
    )
    active_org = assert_org_active_for_execution(db, ctx.effective_org_id)
    org_id = ctx.effective_org_id
    if org_id is None:
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    contest = _load_contest_with_relations(db, contest_id)
    if (
        contest is None
        or contest.org_id != org_id
        or contest.status == ContestStatus.DRAFT.value
    ):
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    is_enrolled, enrolled_via, _participant = _resolve_student_enrollment(
        db, ctx=ctx, contest=contest
    )
    if not is_enrolled:
        if ctx.actor_user.role == Role.TEACHER:
            raise ApiError(403, "FORBIDDEN", "You are not authorized to submit to this contest")
        if contest.enrollment_mode == EnrollmentMode.ORG_OPEN.value:
            raise ApiError(
                403,
                "CONTEST_REGISTRATION_REQUIRED",
                "You must register for this contest before submitting",
            )
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    if now < contest.start_at:
        raise ApiError(409, "CONTEST_NOT_STARTED", "Contest has not started yet")
    if contest.status in (ContestStatus.ENDED.value, ContestStatus.FINALIZED.value) or now >= contest.end_at:
        raise ApiError(409, "CONTEST_ENDED", "Contest has ended; submissions are closed")

    if ctx.actor_user.role == Role.STUDENT and contest.is_exam_mode and contest.single_device_lock:
        ensure_student_exam_session_bound(
            db,
            redis_cache=redis_cache,
            ctx=ctx,
            contest=contest,
            enrolled_via=enrolled_via or EnrolledVia.CLASS,
            client_ip=client_ip,
            now_utc=now,
            audit_recorder=audit_recorder,
        )
        contest = _load_contest_with_relations(db, contest_id)
        assert contest is not None

    normalized_label = label.strip().upper()
    _ensure_contest_problems_pinned(db, contest, testcases_dir=settings.testcases_dir, now=now)

    cp = db.execute(
        select(ContestProblem)
        .options(selectinload(ContestProblem.problem))
        .where(
            ContestProblem.contest_id == contest.id,
            ContestProblem.label == normalized_label,
        )
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if cp is None:
        raise ApiError(404, "NOT_FOUND", "Contest problem not found")

    pinned_bundle = _resolve_pinned_bundle_for_submission(db, cp)
    problem = cp.problem
    pinned_time_ms = (
        cp.pinned_time_limit_ms
        if cp.pinned_time_limit_ms is not None
        else problem.time_limit_ms
    )
    pinned_mem_kb = (
        cp.pinned_memory_limit_kb
        if cp.pinned_memory_limit_kb is not None
        else problem.memory_limit_kb
    )
    limits = compute_effective_limits(
        time_limit_ms=pinned_time_ms,
        memory_limit_kb=pinned_mem_kb,
        language=language,
        strict_limits=bool(problem.strict_limits),
        language_limit_overrides=problem.language_limit_overrides_json,
    )

    judge_job_id = generate_job_id("submission")
    fairness_org_id = active_org.id if active_org is not None else None
    org_slot_acquired = False
    if active_org is not None:
        slot = acquire_org_judge_slot(
            redis_cache,
            org_id=active_org.id,
            job_id=judge_job_id,
            max_concurrent=active_org.max_concurrent_submissions,
            ttl_seconds=settings.org_judge_inflight_ttl_seconds,
        )
        if not slot.allowed:
            raise judge_concurrency_exceeded_error()
        org_slot_acquired = True

    rate_result = acquire_submission_rate_limit(
        redis_cache,
        user_id=ctx.actor_user.id,
        job_id=judge_job_id,
        max_submissions=settings.submission_rate_limit_max_submissions,
        window_seconds=settings.submission_rate_limit_window_seconds,
        cooldown_seconds=settings.submission_cooldown_seconds,
    )
    if not rate_result.allowed:
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=judge_job_id,
                )
            except Exception:
                logger.warning(
                    "failed to release org judge slot after contest rate-limit rejection",
                    extra={"judge_job_id": judge_job_id, "org_id": fairness_org_id},
                )
        raise _rate_limit_error(rate_result.reason, rate_result.retry_after_seconds)

    resolved_via = enrolled_via or EnrolledVia.CLASS
    submission = Submission(
        org_id=contest.org_id,
        user_id=ctx.actor_user.id,
        problem_id=problem.id,
        judge_job_id=judge_job_id,
        context_type="contest",
        context_id=contest.id,
        language=language,
        bundle_id=pinned_bundle.bundle_id,
        bundle_version=pinned_bundle.version,
        status="pending",
        verdict=None,
        passed_cases=0,
        total_cases=pinned_bundle.testcase_count,
        is_terminal=False,
        created_at=now,
    )
    try:
        if fairness_org_id is not None:
            assert_org_active_for_execution(db, fairness_org_id, lock_share=True)
        contest_lock_stmt = (
            select(Contest)
            .where(Contest.id == contest.id)
            .execution_options(populate_existing=True)
        )
        if is_mysql_session(db):
            contest_lock_stmt = contest_lock_stmt.with_for_update(read=True)
        locked_contest = db.execute(contest_lock_stmt).scalar_one_or_none()
        if (
            locked_contest is None
            or locked_contest.status in (ContestStatus.ENDED.value, ContestStatus.FINALIZED.value)
            or now >= locked_contest.end_at
        ):
            raise ApiError(409, "CONTEST_ENDED", "Contest has ended; submissions are closed")
        if now < locked_contest.start_at:
            raise ApiError(409, "CONTEST_NOT_STARTED", "Contest has not started yet")
        _upsert_active_participant(
            db,
            contest_id=contest.id,
            org_id=contest.org_id,
            user_id=ctx.actor_user.id,
            enrolled_via=resolved_via,
            now=now,
        )
        db.add(submission)
        db.flush()
        db.add(
            SubmissionDetail(
                submission_id=submission.id,
                source_code=payload.source_code,
            )
        )
        exam_submission_audit: AuditEvent | None = None
        if locked_contest.is_exam_mode:
            req_ctx = get_audit_request_context()
            resolved_ip = client_ip or req_ctx.ip_address
            code_sha256 = hashlib.sha256(payload.source_code.encode("utf-8")).hexdigest()
            exam_submission_audit = AuditEvent(
                event_type="contest.submission_created",
                actor_user_id=ctx.actor_user.id,
                actor_username=ctx.actor_user.username,
                actor_role=ctx.actor_user.role.value,
                target_org_id=contest.org_id,
                resource_type="submission",
                resource_id=str(submission.id),
                metadata={
                    "submission_id": submission.id,
                    "contest_id": contest.id,
                    "problem_id": problem.id,
                    "label": cp.label,
                    "language": language,
                    "code_sha256": code_sha256,
                    "ip_address": resolved_ip,
                    "user_agent": req_ctx.user_agent,
                },
            )
            stage_audit_event(db, exam_submission_audit, audit_recorder=audit_recorder)
        db.commit()
        if exam_submission_audit is not None and audit_recorder is not None:
            emit_post_commit_audit(audit_recorder, exam_submission_audit)
    except Exception:
        db.rollback()
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=judge_job_id,
                )
            except Exception:
                logger.exception(
                    "failed to release org judge slot after contest submission DB error",
                    extra={"judge_job_id": judge_job_id, "org_id": fairness_org_id},
                )
        try:
            rollback_submission_rate_limit(
                redis_cache,
                user_id=ctx.actor_user.id,
                member=rate_result.member,
            )
        except Exception:
            logger.exception(
                "failed to roll back submission rate limit after contest submission DB error",
                extra={"judge_job_id": judge_job_id, "user_id": ctx.actor_user.id},
            )
        raise

    envelope = build_submission_job_envelope(
        job_id=judge_job_id,
        language=language,
        source_code=payload.source_code,
        time_limit_ms=limits.time_limit_ms,
        memory_limit_kb=limits.memory_limit_kb,
        bundle_id=pinned_bundle.bundle_id,
        bundle_version=pinned_bundle.version,
        reply_to=settings.judge_result_stream,
    )

    try:
        enqueue_judge_job(redis_mq, STREAM_JOBS_NORMAL, envelope)
    except Exception as exc:
        logger.exception(
            "failed to enqueue contest submission job to redis-mq",
            extra={
                "submission_id": submission.id,
                "contest_id": contest.id,
                "judge_job_id": judge_job_id,
            },
        )
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=judge_job_id,
                )
            except Exception:
                logger.exception(
                    "failed to release org judge slot after contest enqueue error",
                    extra={"judge_job_id": judge_job_id, "org_id": fairness_org_id},
                )
        _mark_enqueue_failure_terminal(db, submission.id, problem.id)
        raise ApiError(
            503,
            "JUDGE_QUEUE_UNAVAILABLE",
            "Judge queue is temporarily unavailable",
        ) from exc

    blind_masked = should_mask_oi_submission(
        contest, actor_role=ctx.actor_user.role, now_utc=now
    )
    return submission_to_summary(
        submission,
        problem_code=problem.problem_code,
        username=ctx.actor_user.username,
        display_name=ctx.actor_user.display_name,
        blind_masked=blind_masked,
    )


def create_upsolve_submission(
    db: Session,
    *,
    ctx: AuthContext,
    contest_id: int,
    label: str,
    payload: SubmissionCreateRequest,
    redis_cache: Redis,
    redis_mq: Redis,
    settings: Settings,
    now_utc: dt.datetime | None = None,
) -> SubmissionSummaryResponse:
    try:
        language = normalize_submission_language(payload.language)
        validate_submission_source_code(payload.source_code)
    except SubmissionValidationError as exc:
        raise ApiError(exc.status_code, exc.code, exc.detail) from exc

    now = (
        normalize_utc_naive(now_utc)
        if now_utc is not None
        else get_clock_now(redis_cache=redis_cache, settings=settings)
    )
    active_org = assert_org_active_for_execution(db, ctx.effective_org_id)
    org_id = ctx.effective_org_id
    if org_id is None:
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    contest = _load_contest_with_relations(db, contest_id)
    if (
        contest is None
        or contest.org_id != org_id
        or contest.status == ContestStatus.DRAFT.value
    ):
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    is_enrolled, _enrolled_via, _participant = _resolve_student_enrollment(
        db, ctx=ctx, contest=contest
    )
    if not is_enrolled:
        if ctx.actor_user.role == Role.TEACHER:
            raise ApiError(403, "FORBIDDEN", "You are not authorized to submit to this contest")
        if contest.enrollment_mode == EnrollmentMode.ORG_OPEN.value:
            raise ApiError(
                403,
                "CONTEST_REGISTRATION_REQUIRED",
                "You must register for this contest before upsolving",
            )
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    phase = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )
    if phase not in (EffectiveContestPhase.ENDED, EffectiveContestPhase.FINALIZED):
        raise ApiError(
            409,
            "CONTEST_NOT_ENDED",
            "Upsolving is only available after the contest has ended",
        )
    if not contest.upsolving_enabled:
        raise ApiError(
            403,
            "UPSOLVING_DISABLED",
            "Upsolving is not enabled for this contest",
        )

    normalized_label = label.strip().upper()
    cp = db.execute(
        select(ContestProblem)
        .options(selectinload(ContestProblem.problem))
        .where(
            ContestProblem.contest_id == contest.id,
            ContestProblem.label == normalized_label,
        )
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if cp is None:
        raise ApiError(404, "NOT_FOUND", "Contest problem not found")

    problem = cp.problem
    bundle: TestBundle | None = None
    eff_time_ms = problem.time_limit_ms
    eff_mem_kb = problem.memory_limit_kb
    if problem.active_test_bundle_id is not None and problem.status != "archived":
        try:
            bundle = verify_active_test_bundle_for_publish(
                db, problem, testcases_dir=settings.testcases_dir
            )
        except ApiError:
            bundle = None
    if bundle is None:
        bundle = _resolve_pinned_bundle_for_submission(db, cp)
        if cp.pinned_time_limit_ms is not None:
            eff_time_ms = cp.pinned_time_limit_ms
        if cp.pinned_memory_limit_kb is not None:
            eff_mem_kb = cp.pinned_memory_limit_kb

    limits = compute_effective_limits(
        time_limit_ms=eff_time_ms,
        memory_limit_kb=eff_mem_kb,
        language=language,
        strict_limits=bool(problem.strict_limits),
        language_limit_overrides=problem.language_limit_overrides_json,
    )

    judge_job_id = generate_job_id("submission")
    fairness_org_id = active_org.id if active_org is not None else None
    org_slot_acquired = False
    if active_org is not None:
        slot = acquire_org_judge_slot(
            redis_cache,
            org_id=active_org.id,
            job_id=judge_job_id,
            max_concurrent=active_org.max_concurrent_submissions,
            ttl_seconds=settings.org_judge_inflight_ttl_seconds,
        )
        if not slot.allowed:
            raise judge_concurrency_exceeded_error()
        org_slot_acquired = True

    rate_result = acquire_submission_rate_limit(
        redis_cache,
        user_id=ctx.actor_user.id,
        job_id=judge_job_id,
        max_submissions=settings.submission_rate_limit_max_submissions,
        window_seconds=settings.submission_rate_limit_window_seconds,
        cooldown_seconds=settings.submission_cooldown_seconds,
    )
    if not rate_result.allowed:
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=judge_job_id,
                )
            except Exception:
                logger.warning(
                    "failed to release org judge slot after upsolve rate-limit rejection",
                    extra={"judge_job_id": judge_job_id, "org_id": fairness_org_id},
                )
        raise _rate_limit_error(rate_result.reason, rate_result.retry_after_seconds)

    submission = Submission(
        org_id=contest.org_id,
        user_id=ctx.actor_user.id,
        problem_id=problem.id,
        judge_job_id=judge_job_id,
        context_type="upsolving",
        context_id=contest.id,
        language=language,
        bundle_id=bundle.bundle_id,
        bundle_version=bundle.version,
        status="pending",
        verdict=None,
        passed_cases=0,
        total_cases=bundle.testcase_count,
        is_terminal=False,
        created_at=now,
    )
    try:
        if fairness_org_id is not None:
            assert_org_active_for_execution(db, fairness_org_id, lock_share=True)
        db.add(submission)
        db.flush()
        db.add(
            SubmissionDetail(
                submission_id=submission.id,
                source_code=payload.source_code,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=judge_job_id,
                )
            except Exception:
                logger.exception(
                    "failed to release org judge slot after upsolve submission DB error",
                    extra={"judge_job_id": judge_job_id, "org_id": fairness_org_id},
                )
        try:
            rollback_submission_rate_limit(
                redis_cache,
                user_id=ctx.actor_user.id,
                member=rate_result.member,
            )
        except Exception:
            logger.exception(
                "failed to roll back submission rate limit after upsolve DB error",
                extra={"judge_job_id": judge_job_id, "user_id": ctx.actor_user.id},
            )
        raise

    envelope = build_submission_job_envelope(
        job_id=judge_job_id,
        language=language,
        source_code=payload.source_code,
        time_limit_ms=limits.time_limit_ms,
        memory_limit_kb=limits.memory_limit_kb,
        bundle_id=bundle.bundle_id,
        bundle_version=bundle.version,
        reply_to=settings.judge_result_stream,
    )
    try:
        enqueue_judge_job(redis_mq, STREAM_JOBS_NORMAL, envelope)
    except Exception as exc:
        logger.exception(
            "failed to enqueue upsolving submission job to redis-mq",
            extra={
                "submission_id": submission.id,
                "contest_id": contest.id,
                "judge_job_id": judge_job_id,
            },
        )
        if org_slot_acquired and fairness_org_id is not None:
            try:
                release_org_judge_slot(
                    redis_cache,
                    org_id=fairness_org_id,
                    job_id=judge_job_id,
                )
            except Exception:
                logger.exception(
                    "failed to release org judge slot after upsolve enqueue error",
                    extra={"judge_job_id": judge_job_id, "org_id": fairness_org_id},
                )
        _mark_enqueue_failure_terminal(db, submission.id, problem.id)
        raise ApiError(
            503,
            "JUDGE_QUEUE_UNAVAILABLE",
            "Judge queue is temporarily unavailable",
        ) from exc

    return submission_to_summary(
        submission,
        problem_code=problem.problem_code,
        username=ctx.actor_user.username,
        display_name=ctx.actor_user.display_name,
        blind_masked=False,
    )


def list_student_contest_submissions(
    db: Session,
    *,
    ctx: AuthContext,
    contest_id: int,
    label: str | None = None,
    context_type: Literal["all", "contest", "upsolving"] = "all",
    page: int = 1,
    page_size: int = 50,
    now_utc: dt.datetime | None = None,
) -> ContestSubmissionListResponse:
    now = _effective_now(now_utc)
    org_id = ctx.effective_org_id
    if org_id is None:
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    contest = _load_contest_with_relations(db, contest_id)
    if (
        contest is None
        or contest.org_id != org_id
        or contest.status == ContestStatus.DRAFT.value
    ):
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    is_enrolled, _via, _part = _resolve_student_enrollment(db, ctx=ctx, contest=contest)
    if not is_enrolled:
        if ctx.actor_user.role == Role.TEACHER:
            raise ApiError(403, "FORBIDDEN", "You are not authorized to access this contest")
        if contest.enrollment_mode == EnrollmentMode.ORG_OPEN.value:
            raise ApiError(
                403,
                "CONTEST_REGISTRATION_REQUIRED",
                "Register for this contest to view submissions",
            )
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    blind_masked = should_mask_oi_submission(
        contest, actor_role=ctx.actor_user.role, now_utc=now
    )
    label_by_problem_id = {link.problem_id: link.label for link in contest.problem_links}
    problem_id_by_label = {link.label.upper(): link.problem_id for link in contest.problem_links}

    context_filter = (
        Submission.context_type.in_(("contest", "upsolving"))
        if context_type == "all"
        else Submission.context_type == context_type
    )
    filters: list[Any] = [
        context_filter,
        Submission.context_id == contest.id,
        Submission.user_id == ctx.actor_user.id,
    ]
    if label is not None:
        pid = problem_id_by_label.get(label.strip().upper())
        if pid is None:
            return ContestSubmissionListResponse(
                items=[],
                total=0,
                page=page,
                page_size=page_size,
                blind_masked=blind_masked,
            )
        filters.append(Submission.problem_id == pid)

    total = int(db.execute(select(func.count(Submission.id)).where(*filters)).scalar_one())
    offset = (page - 1) * page_size
    rows = (
        db.execute(
            select(Submission)
            .options(selectinload(Submission.user), selectinload(Submission.problem))
            .where(*filters)
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        .scalars()
        .all()
    )

    items = [
        ContestSubmissionItemResponse(
            **submission_to_summary(
                row,
                blind_masked=(blind_masked and row.context_type == "contest"),
            ).model_dump(),
            label=label_by_problem_id.get(row.problem_id),
        )
        for row in rows
    ]
    return ContestSubmissionListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        blind_masked=blind_masked,
    )


PROBLEM_DISCUSSION_LOCKED_CODE = "PROBLEM_DISCUSSION_LOCKED_BY_CONTEST"
PROBLEM_DISCUSSION_LOCKED_MESSAGE = "该题目正在本机构比赛中，讨论区暂已锁定"


def is_problem_discussion_locked_for_org(
    db: Session,
    org_id: int,
    problem_id: int,
    now_utc: dt.datetime | None = None,
) -> bool:
    now = _effective_now(now_utc)
    hit = db.execute(
        select(ContestProblem.contest_id)
        .join(Contest, Contest.id == ContestProblem.contest_id)
        .where(
            ContestProblem.problem_id == problem_id,
            ContestProblem.org_id == org_id,
            Contest.org_id == org_id,
            Contest.status.in_((ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)),
            Contest.start_at <= now,
            Contest.end_at > now,
        )
        .limit(1)
    ).scalar_one_or_none()
    return hit is not None


def get_locked_discussion_problem_ids_for_org(
    db: Session,
    org_id: int,
    problem_ids: Sequence[int] | None = None,
    now_utc: dt.datetime | None = None,
) -> set[int]:
    if problem_ids is not None and len(problem_ids) == 0:
        return set()
    now = _effective_now(now_utc)
    filters: list[Any] = [
        ContestProblem.org_id == org_id,
        Contest.org_id == org_id,
        Contest.status.in_((ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)),
        Contest.start_at <= now,
        Contest.end_at > now,
    ]
    if problem_ids is not None:
        unique_ids = list(dict.fromkeys(int(pid) for pid in problem_ids))
        filters.append(ContestProblem.problem_id.in_(unique_ids))
    rows = db.execute(
        select(ContestProblem.problem_id)
        .join(Contest, Contest.id == ContestProblem.contest_id)
        .where(*filters)
        .distinct()
    ).scalars().all()
    return {int(pid) for pid in rows}


def student_contest_problem_ids(ctx: AuthContext, *, now_utc: dt.datetime):
    """Problems available through class membership or explicit contest registration."""
    org_id = ctx.effective_org_id
    participant = exists().where(
        ContestParticipant.contest_id == Contest.id,
        ContestParticipant.user_id == ctx.actor_user.id,
        or_(
            Contest.enrollment_mode != EnrollmentMode.CLASSES.value,
            ContestParticipant.enrolled_via == EnrolledVia.WHITELIST.value,
        ),
    )
    class_member = exists(
        select(1)
        .select_from(ContestTargetClass)
        .join(ClassStudent, ClassStudent.class_id == ContestTargetClass.class_id)
        .where(
            ContestTargetClass.contest_id == Contest.id,
            ContestTargetClass.org_id == org_id,
            ClassStudent.org_id == org_id,
            ClassStudent.student_id == ctx.actor_user.id,
        )
    )
    return (
        select(ContestProblem.problem_id)
        .join(Contest, Contest.id == ContestProblem.contest_id)
        .where(
            ContestProblem.org_id == org_id,
            Contest.org_id == org_id,
            Contest.status != ContestStatus.DRAFT.value,
            Contest.start_at <= now_utc,
            or_(
                Contest.upsolving_enabled.is_(True),
                and_(
                    Contest.status.in_((ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)),
                    Contest.end_at > now_utc,
                ),
            ),
            or_(participant, and_(Contest.enrollment_mode == EnrollmentMode.CLASSES.value, class_member)),
        )
    )


def can_view_problem_via_started_contest(
    db: Session,
    ctx: AuthContext,
    problem_id: int,
    *,
    now_utc: dt.datetime | None = None,
) -> bool:
    org_id = ctx.effective_org_id
    if org_id is None:
        return False
    now = _effective_now(now_utc)
    if ctx.actor_user.role == Role.STUDENT:
        query = student_contest_problem_ids(ctx, now_utc=now)
        return db.scalar(query.where(ContestProblem.problem_id == problem_id).limit(1)) is not None
    contests = (
        db.execute(
            select(Contest)
            .join(ContestProblem, ContestProblem.contest_id == Contest.id)
            .options(selectinload(Contest.target_classes))
            .where(
                ContestProblem.problem_id == problem_id,
                Contest.org_id == org_id,
                Contest.status != ContestStatus.DRAFT.value,
                Contest.start_at <= now,
                or_(
                    and_(
                        Contest.status.in_(
                            (ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)
                        ),
                        Contest.end_at > now,
                    ),
                    Contest.upsolving_enabled.is_(True),
                ),
            )
        )
        .scalars()
        .all()
    )
    for contest in contests:
        is_enrolled, _via, _part = _resolve_student_enrollment(db, ctx=ctx, contest=contest)
        if is_enrolled:
            return True
    return False


def get_active_exam_lock_status(
    db: Session,
    *,
    ctx: AuthContext,
    now_utc: dt.datetime | None = None,
) -> ActiveExamLockResponse:
    now = _effective_now(now_utc)
    lock = get_active_student_exam_lock(
        db,
        ctx,
        now_utc=now,
        require_workspace_lock=False,
    )
    if lock is None:
        return ActiveExamLockResponse(
            is_locked=False,
            in_active_exam=False,
            server_time_utc=now,
        )
    return ActiveExamLockResponse(
        is_locked=bool(lock.lock_workspace_tree),
        in_active_exam=True,
        contest_id=lock.contest_id,
        contest_title=lock.contest_title,
        end_at=lock.end_at,
        lock_workspace_tree=bool(lock.lock_workspace_tree),
        single_device_lock=bool(lock.single_device_lock),
        server_time_utc=now,
    )


def enter_contest(
    db: Session,
    *,
    ctx: AuthContext,
    contest_id: int,
    redis_cache: Redis | None,
    audit_recorder: AuditRecorder | None = None,
    client_ip: str | None = None,
    now_utc: dt.datetime | None = None,
) -> ExamEnterResponse:
    now = _effective_now(now_utc)
    org_id = ctx.effective_org_id
    if org_id is None:
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    contest = _load_contest_with_relations(db, contest_id)
    if (
        contest is None
        or contest.org_id != org_id
        or contest.status == ContestStatus.DRAFT.value
    ):
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    is_enrolled, enrolled_via, _participant = _resolve_student_enrollment(
        db, ctx=ctx, contest=contest
    )
    if not is_enrolled:
        if ctx.actor_user.role == Role.TEACHER:
            raise ApiError(403, "FORBIDDEN", "You are not authorized to access this contest")
        if contest.enrollment_mode == EnrollmentMode.ORG_OPEN.value:
            raise ApiError(
                403,
                "CONTEST_REGISTRATION_REQUIRED",
                "You must register for this contest before entering",
            )
        raise ApiError(404, "NOT_FOUND", "Contest not found")

    if now < contest.start_at and ctx.actor_user.role == Role.STUDENT:
        raise ApiError(409, "CONTEST_NOT_STARTED", "Contest has not started yet")
    if (
        contest.status in (ContestStatus.ENDED.value, ContestStatus.FINALIZED.value)
        or now >= contest.end_at
    ) and ctx.actor_user.role == Role.STUDENT:
        raise ApiError(409, "CONTEST_ENDED", "Contest has ended")

    bind_result = ensure_student_exam_session_bound(
        db,
        redis_cache=redis_cache,
        ctx=ctx,
        contest=contest,
        enrolled_via=enrolled_via or EnrolledVia.CLASS,
        client_ip=client_ip,
        now_utc=now,
        audit_recorder=audit_recorder,
    )
    return ExamEnterResponse(
        contest_id=contest.id,
        is_exam_mode=bool(contest.is_exam_mode),
        lock_workspace_tree=bool(contest.lock_workspace_tree),
        single_device_lock=bool(contest.single_device_lock),
        session_bound=bind_result.session_bound,
        handover_detected=bind_result.handover_detected,
        revoked_other_sessions=bind_result.revoked_other_sessions,
        active_exam_ip=bind_result.active_exam_ip,
        server_time_utc=now,
    )


def get_teach_contest_proctor(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    now_utc: dt.datetime | None = None,
) -> TeachContestProctorResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=False
    )
    visible_student_ids = _restrict_student_ids_for_partial_teacher(
        db, scoped, contest, teacher_class_ids
    )
    effective_status = derive_effective_contest_phase(
        status=contest.status,
        start_at=contest.start_at,
        end_at=contest.end_at,
        now_utc=now,
    )

    participants_by_uid: dict[int, TeachContestProctorParticipantResponse] = {}
    for part in contest.participants:
        uid = int(part.user_id)
        if visible_student_ids is not None and uid not in visible_student_ids:
            continue
        user = part.user
        parsed_alerts = [
            ProctorAlertResponse(**item)
            for item in parse_proctor_alerts(part.proctor_alerts_json)
        ]
        unack_count = sum(1 for item in parsed_alerts if item.acknowledged_at is None)
        participants_by_uid[uid] = TeachContestProctorParticipantResponse(
            user_id=uid,
            username=user.username,
            display_name=user.display_name,
            enrolled_via=EnrolledVia(part.enrolled_via),
            participation_status=ParticipationStatus(part.participation_status),
            submission_count=int(part.submission_count),
            score=int(part.score),
            solved_count=int(part.solved_count),
            penalty=int(part.penalty),
            last_effective_at=part.last_effective_at,
            problem_states=dict(part.problem_states_json or {}),
            active_exam_ip=part.active_exam_ip,
            active_exam_session_prefix=session_prefix(part.active_exam_session_id),
            proctor_alerts=parsed_alerts,
            unacknowledged_alert_count=unack_count,
            joined_at=part.joined_at,
        )

    if contest.enrollment_mode == EnrollmentMode.CLASSES.value:
        target_cids = {int(tc.class_id) for tc in contest.target_classes}
        if scoped.actor_user.role == Role.TEACHER and target_cids and not target_cids.issubset(teacher_class_ids):
            target_cids = target_cids & teacher_class_ids
        if target_cids:
            roster_rows = db.execute(
                select(User.id, User.username, User.display_name)
                .join(ClassStudent, ClassStudent.student_id == User.id)
                .where(
                    ClassStudent.org_id == contest.org_id,
                    ClassStudent.class_id.in_(sorted(target_cids)),
                    User.org_id == contest.org_id,
                    User.role == Role.STUDENT.value,
                    User.status == UserStatus.ACTIVE.value,
                )
                .distinct()
            ).all()
            for uid_raw, uname, dname in roster_rows:
                uid = int(uid_raw)
                if uid in participants_by_uid:
                    continue
                if visible_student_ids is not None and uid not in visible_student_ids:
                    continue
                participants_by_uid[uid] = TeachContestProctorParticipantResponse(
                    user_id=uid,
                    username=str(uname),
                    display_name=str(dname),
                    enrolled_via=EnrolledVia.CLASS,
                    participation_status=ParticipationStatus.ENROLLED,
                    submission_count=0,
                    score=0,
                    solved_count=0,
                    penalty=0,
                    last_effective_at=None,
                    problem_states={},
                    active_exam_ip=None,
                    active_exam_session_prefix=None,
                    proctor_alerts=[],
                    unacknowledged_alert_count=0,
                    joined_at=None,
                )

    participants_list = sorted(
        participants_by_uid.values(),
        key=lambda item: (
            -item.unacknowledged_alert_count,
            -len(item.proctor_alerts),
            -item.score,
            item.penalty,
            item.username.lower(),
        ),
    )
    active_count = sum(
        1
        for p in participants_list
        if p.participation_status == ParticipationStatus.ACTIVE or p.submission_count > 0
    )
    total_alerts = sum(len(p.proctor_alerts) for p in participants_list)
    unack_alerts = sum(p.unacknowledged_alert_count for p in participants_list)

    return TeachContestProctorResponse(
        contest_id=contest.id,
        contest_title=contest.title,
        scoring_mode=ScoringMode(contest.scoring_mode),
        status=ContestStatus(contest.status),
        effective_status=effective_status,
        is_exam_mode=bool(contest.is_exam_mode),
        hide_standings_from_students=bool(contest.hide_standings_from_students),
        disclose_exam_rank_to_students=bool(contest.disclose_exam_rank_to_students),
        lock_workspace_tree=bool(contest.lock_workspace_tree),
        single_device_lock=bool(contest.single_device_lock),
        total_participants=len(participants_list),
        active_participants=active_count,
        total_alerts=total_alerts,
        unacknowledged_alerts=unack_alerts,
        server_time_utc=now,
        participants=participants_list,
    )


def acknowledge_contest_participant_alerts(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    contest_id: int,
    user_id: int,
    redis_cache: Redis | None = None,
    audit_recorder: AuditRecorder | None = None,
    now_utc: dt.datetime | None = None,
) -> ProctorAlertsAcknowledgeResponse:
    now = _effective_now(now_utc)
    contest, teacher_class_ids = _get_authorized_teach_contest(
        db, scoped, contest_id, require_write=False
    )
    visible_student_ids = _restrict_student_ids_for_partial_teacher(
        db, scoped, contest, teacher_class_ids
    )
    if visible_student_ids is not None and user_id not in visible_student_ids:
        raise ApiError(
            403,
            "FORBIDDEN",
            "You are not authorized to manage proctor alerts for this student",
        )

    part_stmt = (
        select(ContestParticipant)
        .where(
            ContestParticipant.contest_id == contest.id,
            ContestParticipant.user_id == user_id,
        )
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        part_stmt = part_stmt.with_for_update()
    participant = db.execute(part_stmt).scalar_one_or_none()
    if participant is None:
        raise ApiError(404, "NOT_FOUND", "Contest participant not found")

    now_iso = f"{now.isoformat()}Z"
    raw_alerts = [
        dict(item)
        for item in parse_proctor_alerts(participant.proctor_alerts_json)
    ]
    acknowledged_count = 0
    for alert in raw_alerts:
        if alert.get("acknowledged_at") is None:
            alert["acknowledged_by"] = scoped.actor_user.id
            alert["acknowledged_at"] = now_iso
            acknowledged_count += 1

    if acknowledged_count > 0:
        participant.proctor_alerts_json = list(raw_alerts)
        participant.updated_at = now

        audit_event = _build_org_audit_event(
            scoped,
            native_event_type="contest.exam_alerts_acknowledged",
            resource_type="contest_participant",
            resource_id=f"{contest.id}:{user_id}",
            action="acknowledge_exam_alerts",
            metadata={
                "contest_id": contest.id,
                "participant_user_id": user_id,
                "acknowledged_count": acknowledged_count,
                "total_alerts": len(raw_alerts),
            },
        )
        stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
        db.commit()
        if redis_cache is not None:
            from app.modules.profiles.cache import invalidate_profile_analytics_cache

            invalidate_profile_analytics_cache(redis_cache, user_id)
        if audit_recorder is not None:
            emit_post_commit_audit(audit_recorder, audit_event)
    else:
        db.rollback()

    parsed_out = [ProctorAlertResponse(**item) for item in raw_alerts]
    return ProctorAlertsAcknowledgeResponse(
        contest_id=contest.id,
        user_id=user_id,
        acknowledged_count=acknowledged_count,
        unacknowledged_alert_count=sum(
            1 for item in parsed_out if item.acknowledged_at is None
        ),
        proctor_alerts=parsed_out,
    )
