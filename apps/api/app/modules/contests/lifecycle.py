from __future__ import annotations

import datetime as dt
import logging
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from redis import Redis
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.core.clock import get_clock_now, normalize_utc_naive
from app.models.classroom import ClassStudent
from app.models.contest import (
    Contest,
    ContestParticipant,
    ContestProblem,
    ContestTargetClass,
)
from app.models.org_user import User
from app.models.submission import Submission
from app.modules.auth.types import Role, UserStatus
from app.modules.contests.scoring import (
    ContestProblemSpec,
    ContestStatus,
    ContestSubmissionRecord,
    EnrolledVia,
    EnrollmentMode,
    ParticipantScoringResult,
    ParticipationStatus,
    compute_freeze_at,
    evaluate_participant_dual_view,
    rank_participants,
)
from app.modules.contests.standings import refresh_contest_standings_cache
from app.modules.orgs.quotas import is_mysql_session
from app.modules.profiles.cache import invalidate_profile_analytics_cache_many

if TYPE_CHECKING:
    from app.worker import WorkerContext

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ContestLifecycleReport:
    started_count: int
    ended_count: int
    finalized_count: int


def _is_missing_table_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "1146" in msg or "no such table" in msg or "doesn't exist" in msg


def transition_scheduled_contest_to_running(
    db: Session,
    redis_cache: Redis | None,
    *,
    contest_id: int,
    testcases_dir: str | Path,
    now: dt.datetime,
) -> bool:
    resolved_now = normalize_utc_naive(now)
    contest_preview = db.get(Contest, contest_id)
    if (
        contest_preview is None
        or contest_preview.status != ContestStatus.SCHEDULED.value
        or contest_preview.start_at > resolved_now
    ):
        db.rollback()
        return False

    from app.modules.contests.service import _ensure_contest_problems_pinned

    _ensure_contest_problems_pinned(
        db,
        contest_preview,
        testcases_dir=testcases_dir,
        now=resolved_now,
    )

    stmt = (
        select(Contest)
        .where(Contest.id == contest_id)
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    contest = db.execute(stmt).scalar_one_or_none()
    if (
        contest is None
        or contest.status != ContestStatus.SCHEDULED.value
        or contest.start_at > resolved_now
    ):
        db.rollback()
        return False

    contest.status = ContestStatus.RUNNING.value
    contest.standings_version = int(contest.standings_version) + 1
    contest.updated_at = resolved_now
    db.commit()

    refresh_contest_standings_cache(db, redis_cache, contest.id)
    return True


def transition_running_contest_to_ended(
    db: Session,
    redis_cache: Redis | None,
    *,
    contest_id: int,
    now: dt.datetime,
) -> bool:
    resolved_now = normalize_utc_naive(now)
    stmt = (
        select(Contest)
        .where(Contest.id == contest_id)
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    contest = db.execute(stmt).scalar_one_or_none()
    if (
        contest is None
        or contest.status != ContestStatus.RUNNING.value
        or contest.end_at > resolved_now
    ):
        db.rollback()
        return False

    contest.status = ContestStatus.ENDED.value
    if int(contest.freeze_minutes_before_end) > 0 and contest.unfrozen_at is None:
        contest.unfrozen_at = resolved_now
    contest.standings_version = int(contest.standings_version) + 1
    contest.updated_at = resolved_now
    db.commit()

    refresh_contest_standings_cache(db, redis_cache, contest.id)
    return True


def finalize_contest_in_db(
    db: Session,
    *,
    contest_id: int,
    now: dt.datetime,
    force_recompute: bool = False,
    contest_already_locked: bool = False,
    backfill_counters: bool = True,
) -> tuple[bool, list[int]]:
    from app.modules.submissions.result_handler import recompute_problem_and_user_status

    resolved_now = normalize_utc_naive(now)
    stmt = (
        select(Contest)
        .where(Contest.id == contest_id)
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db) and not contest_already_locked:
        stmt = stmt.with_for_update()
    contest = db.execute(stmt).scalar_one_or_none()
    if contest is None:
        return False, []

    if not force_recompute and contest.status != ContestStatus.ENDED.value:
        return False, []
    if force_recompute and contest.status not in (
        ContestStatus.ENDED.value,
        ContestStatus.FINALIZED.value,
    ):
        return False, []

    pending_stmt = select(Submission.id).where(
        Submission.context_type == "contest",
        Submission.context_id == contest.id,
        Submission.is_terminal.is_(False),
    )
    if is_mysql_session(db):
        pending_stmt = pending_stmt.with_for_update(read=True)
    pending_count = len(db.execute(pending_stmt).scalars().all())
    if pending_count > 0:
        return False, []

    cp_rows = (
        db.execute(
            select(ContestProblem)
            .where(ContestProblem.contest_id == contest.id)
            .order_by(ContestProblem.sort_order.asc(), ContestProblem.id.asc())
        )
        .scalars()
        .all()
    )
    specs = [
        ContestProblemSpec(
            problem_id=cp.problem_id,
            label=cp.label,
            max_score=int(cp.max_score),
            wrong_penalty=int(cp.wrong_penalty),
        )
        for cp in cp_rows
    ]

    if contest.enrollment_mode == EnrollmentMode.CLASSES.value:
        target_class_ids = [
            int(cid)
            for cid in db.execute(
                select(ContestTargetClass.class_id).where(
                    ContestTargetClass.contest_id == contest.id
                )
            )
            .scalars()
            .all()
        ]
        if target_class_ids:
            roster_uids = {
                int(uid)
                for uid in db.execute(
                    select(ClassStudent.student_id)
                    .join(User, User.id == ClassStudent.student_id)
                    .where(
                        ClassStudent.org_id == contest.org_id,
                        ClassStudent.class_id.in_(target_class_ids),
                        User.org_id == contest.org_id,
                        User.role == Role.STUDENT.value,
                        User.status == UserStatus.ACTIVE.value,
                    )
                )
                .scalars()
                .all()
            }
            existing_uids = {
                int(uid)
                for uid in db.execute(
                    select(ContestParticipant.user_id).where(
                        ContestParticipant.contest_id == contest.id
                    )
                )
                .scalars()
                .all()
            }
            for missing_uid in sorted(roster_uids - existing_uids):
                db.add(
                    ContestParticipant(
                        contest_id=contest.id,
                        org_id=contest.org_id,
                        user_id=missing_uid,
                        enrolled_via=EnrolledVia.CLASS.value,
                        participation_status=ParticipationStatus.ABSENT.value,
                        submission_count=0,
                        score=0,
                        solved_count=0,
                        penalty=0,
                        problem_states_json={},
                        proctor_alerts_json=[],
                        joined_at=resolved_now,
                        updated_at=resolved_now,
                    )
                )
            db.flush()

    part_stmt = (
        select(ContestParticipant)
        .where(ContestParticipant.contest_id == contest.id)
        .order_by(ContestParticipant.id.asc())
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        part_stmt = part_stmt.with_for_update()
    participants = db.execute(part_stmt).scalars().all()

    subs_stmt = (
        select(Submission)
        .where(
            Submission.context_type == "contest",
            Submission.context_id == contest.id,
            Submission.is_terminal.is_(True),
        )
        .order_by(Submission.created_at.asc(), Submission.id.asc())
    )
    if is_mysql_session(db):
        subs_stmt = subs_stmt.with_for_update(read=True)
    terminal_subs = db.execute(subs_stmt).scalars().all()

    records_by_user: dict[int, list[ContestSubmissionRecord]] = defaultdict(list)
    submitters_by_problem: dict[int, set[int]] = defaultdict(set)
    for sub in terminal_subs:
        records_by_user[int(sub.user_id)].append(
            ContestSubmissionRecord(
                submission_id=sub.id,
                problem_id=sub.problem_id,
                verdict=sub.verdict,
                raw_score=sub.raw_score,
                judge_max_score=sub.max_score,
                created_at=sub.created_at,
                is_terminal=True,
            )
        )
        submitters_by_problem[int(sub.problem_id)].add(int(sub.user_id))

    existing_part_uids = {int(p.user_id) for p in participants}
    missing_submitter_uids = sorted(set(records_by_user.keys()) - existing_part_uids)
    if missing_submitter_uids:
        fallback_via = (
            EnrolledVia.CLASS.value
            if contest.enrollment_mode == EnrollmentMode.CLASSES.value
            else (
                EnrolledVia.WHITELIST.value
                if contest.enrollment_mode == EnrollmentMode.WHITELIST.value
                else EnrolledVia.SELF.value
            )
        )
        for uid in missing_submitter_uids:
            p_new = ContestParticipant(
                contest_id=contest.id,
                org_id=contest.org_id,
                user_id=uid,
                enrolled_via=fallback_via,
                participation_status=ParticipationStatus.ACTIVE.value,
                joined_at=resolved_now,
                updated_at=resolved_now,
            )
            db.add(p_new)
            participants.append(p_new)
        db.flush()

    freeze_at = compute_freeze_at(
        end_at=contest.end_at,
        freeze_minutes_before_end=int(contest.freeze_minutes_before_end),
    )
    active_entries: list[tuple[int, ParticipantScoringResult]] = []
    for part in participants:
        user_records = records_by_user.get(int(part.user_id), ())
        dual = evaluate_participant_dual_view(
            contest.scoring_mode,
            specs,
            user_records,
            start_at=contest.start_at,
            end_at=contest.end_at,
            freeze_at=freeze_at,
        )
        part.submission_count = dual.live.submission_count
        part.score = dual.live.score
        part.solved_count = dual.live.solved_count
        part.penalty = dual.live.penalty
        part.last_effective_at = dual.live.last_effective_at
        part.problem_states_json = dual.problem_states_to_json()
        if dual.live.submission_count >= 1:
            active_entries.append((int(part.user_id), dual.live))

    total_participants = len(active_entries)
    ranked = rank_participants(contest.scoring_mode, active_entries)
    rank_by_uid = {item.user_id: item.rank for item in ranked}
    finalized_ts = contest.finalized_at or resolved_now

    for part in participants:
        uid = int(part.user_id)
        if uid in rank_by_uid:
            part.participation_status = ParticipationStatus.ACTIVE.value
            part.final_rank = rank_by_uid[uid]
            part.total_participants = total_participants
            part.final_score = int(part.score)
        else:
            part.participation_status = ParticipationStatus.ABSENT.value
            part.final_rank = None
            part.total_participants = total_participants
            part.final_score = 0
        part.is_finalized = True
        part.finalized_at = finalized_ts
        part.updated_at = resolved_now

    contest.status = ContestStatus.FINALIZED.value
    contest.finalized_at = finalized_ts
    if int(contest.freeze_minutes_before_end) > 0 and contest.unfrozen_at is None:
        contest.unfrozen_at = finalized_ts
    contest.standings_version = int(contest.standings_version) + 1
    contest.updated_at = resolved_now
    db.flush()

    if backfill_counters:
        problem_ids_to_backfill = sorted(
            {int(cp.problem_id) for cp in cp_rows} | set(submitters_by_problem.keys())
        )
        for pid in problem_ids_to_backfill:
            target_uids = sorted(submitters_by_problem.get(pid, set()))
            if not target_uids and not force_recompute:
                continue
            recompute_problem_and_user_status(
                db,
                problem_id=pid,
                user_ids=target_uids,
                fallback_org_by_user={uid: contest.org_id for uid in target_uids},
                now=resolved_now,
            )

    participant_uids = sorted({int(p.user_id) for p in participants})
    return True, participant_uids


def backfill_contest_problem_counters(
    db: Session,
    *,
    contest_id: int,
    now: dt.datetime,
    force_recompute: bool = False,
) -> None:
    from app.modules.submissions.result_handler import recompute_problem_and_user_status

    resolved_now = normalize_utc_naive(now)
    is_mysql = is_mysql_session(db)
    db.rollback()
    contest = db.get(Contest, contest_id)
    if contest is None:
        db.rollback()
        return
    org_id = int(contest.org_id)
    cp_problem_ids = {
        int(pid)
        for pid in db.execute(
            select(ContestProblem.problem_id).where(ContestProblem.contest_id == contest_id)
        )
        .scalars()
        .all()
    }
    sub_pairs = db.execute(
        select(Submission.problem_id, Submission.user_id).where(
            Submission.context_type == "contest",
            Submission.context_id == contest_id,
            Submission.is_terminal.is_(True),
        )
    ).all()
    submitters_by_problem: dict[int, set[int]] = defaultdict(set)
    for pid, uid in sub_pairs:
        submitters_by_problem[int(pid)].add(int(uid))
    db.rollback()

    problem_ids = sorted(cp_problem_ids | set(submitters_by_problem.keys()))
    for pid in problem_ids:
        target_uids = sorted(submitters_by_problem.get(pid, set()))
        if not target_uids and not force_recompute:
            continue
        db.rollback()
        if is_mysql:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
        recompute_problem_and_user_status(
            db,
            problem_id=pid,
            user_ids=target_uids,
            fallback_org_by_user={uid: org_id for uid in target_uids},
            now=resolved_now,
        )
        db.commit()


def finalize_contest(
    db: Session,
    redis_cache: Redis | None,
    *,
    contest_id: int,
    now: dt.datetime,
    force_recompute: bool = False,
) -> bool:
    changed, participant_uids = finalize_contest_in_db(
        db,
        contest_id=contest_id,
        now=now,
        force_recompute=force_recompute,
        backfill_counters=False,
    )
    if not changed:
        db.rollback()
        return False

    db.commit()
    backfill_contest_problem_counters(
        db,
        contest_id=contest_id,
        now=now,
        force_recompute=force_recompute,
    )
    invalidate_profile_analytics_cache_many(redis_cache, participant_uids)
    refresh_contest_standings_cache(db, redis_cache, contest_id)
    return True


def run_contest_lifecycle_once(ctx: WorkerContext) -> ContestLifecycleReport:
    now = get_clock_now(
        worker_ctx=ctx,
        redis_cache=ctx.redis_clients.cache,
        settings=ctx.settings,
    )
    started_count = 0
    ended_count = 0
    finalized_count = 0

    with ctx.session_factory() as db:
        try:
            due_start_ids = [
                int(cid)
                for cid in db.execute(
                    select(Contest.id)
                    .where(
                        Contest.status == ContestStatus.SCHEDULED.value,
                        Contest.start_at <= now,
                    )
                    .order_by(Contest.id.asc())
                )
                .scalars()
                .all()
            ]
        except (ProgrammingError, OperationalError) as exc:
            if _is_missing_table_error(exc):
                logger.debug("contests table not yet migrated; skipping lifecycle tick")
                return ContestLifecycleReport(0, 0, 0)
            raise
        db.rollback()

    for cid in due_start_ids:
        with ctx.session_factory() as db:
            try:
                if transition_scheduled_contest_to_running(
                    db,
                    ctx.redis_clients.cache,
                    contest_id=cid,
                    testcases_dir=ctx.settings.testcases_dir,
                    now=now,
                ):
                    started_count += 1
            except Exception:
                db.rollback()
                logger.exception(
                    "failed to transition scheduled contest to running",
                    extra={"contest_id": cid},
                )

    with ctx.session_factory() as db:
        due_end_ids = [
            int(cid)
            for cid in db.execute(
                select(Contest.id)
                .where(
                    Contest.status == ContestStatus.RUNNING.value,
                    Contest.end_at <= now,
                )
                .order_by(Contest.id.asc())
            )
            .scalars()
            .all()
        ]
        db.rollback()

    for cid in due_end_ids:
        with ctx.session_factory() as db:
            try:
                if transition_running_contest_to_ended(
                    db,
                    ctx.redis_clients.cache,
                    contest_id=cid,
                    now=now,
                ):
                    ended_count += 1
            except Exception:
                db.rollback()
                logger.exception(
                    "failed to transition running contest to ended",
                    extra={"contest_id": cid},
                )

    with ctx.session_factory() as db:
        due_finalize_ids = [
            int(cid)
            for cid in db.execute(
                select(Contest.id)
                .where(Contest.status == ContestStatus.ENDED.value)
                .order_by(Contest.id.asc())
            )
            .scalars()
            .all()
        ]
        db.rollback()

    for cid in due_finalize_ids:
        with ctx.session_factory() as db:
            try:
                if finalize_contest(
                    db,
                    ctx.redis_clients.cache,
                    contest_id=cid,
                    now=now,
                    force_recompute=False,
                ):
                    finalized_count += 1
            except Exception:
                db.rollback()
                logger.exception(
                    "failed to finalize ended contest",
                    extra={"contest_id": cid},
                )

    if started_count or ended_count or finalized_count:
        logger.info(
            "contest lifecycle manager tick completed",
            extra={
                "started_count": started_count,
                "ended_count": ended_count,
                "finalized_count": finalized_count,
            },
        )
    return ContestLifecycleReport(
        started_count=started_count,
        ended_count=ended_count,
        finalized_count=finalized_count,
    )
