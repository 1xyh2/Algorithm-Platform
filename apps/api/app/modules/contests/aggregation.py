from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.contest import Contest, ContestParticipant, ContestProblem
from app.models.submission import Submission
from app.modules.contests.scoring import (
    ContestProblemSpec,
    ContestStatus,
    ContestSubmissionRecord,
    EnrolledVia,
    EnrollmentMode,
    ParticipationStatus,
    compute_freeze_at,
    evaluate_participant_dual_view,
)
from app.modules.orgs.quotas import is_mysql_session


def _load_contest_problem_specs(
    db: Session,
    contest_id: int,
) -> list[ContestProblemSpec]:
    cp_rows = (
        db.execute(
            select(ContestProblem)
            .where(ContestProblem.contest_id == contest_id)
            .order_by(ContestProblem.sort_order.asc(), ContestProblem.id.asc())
        )
        .scalars()
        .all()
    )
    return [
        ContestProblemSpec(
            problem_id=cp.problem_id,
            label=cp.label,
            max_score=int(cp.max_score),
            wrong_penalty=int(cp.wrong_penalty),
        )
        for cp in cp_rows
    ]


def refresh_contest_participant_score(
    db: Session,
    *,
    contest_id: int,
    user_id: int,
    now: dt.datetime,
    bump_standings_version: bool = True,
) -> int | None:
    contest_stmt = (
        select(Contest)
        .where(Contest.id == contest_id)
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        contest_stmt = contest_stmt.with_for_update()
    contest = db.execute(contest_stmt).scalar_one_or_none()
    if contest is None:
        return None

    if contest.status == ContestStatus.FINALIZED.value:
        has_pending_contest_sub = (
            db.execute(
                select(Submission.id)
                .where(
                    Submission.context_type == "contest",
                    Submission.context_id == contest.id,
                    Submission.is_terminal.is_(False),
                )
                .limit(1)
            ).scalar_one_or_none()
            is not None
        )
        if has_pending_contest_sub:
            return int(contest.standings_version)

    specs = _load_contest_problem_specs(db, contest.id)
    if not specs:
        return int(contest.standings_version)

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
        fallback_via = (
            EnrolledVia.CLASS.value
            if contest.enrollment_mode == EnrollmentMode.CLASSES.value
            else (
                EnrolledVia.WHITELIST.value
                if contest.enrollment_mode == EnrollmentMode.WHITELIST.value
                else EnrolledVia.SELF.value
            )
        )
        participant = ContestParticipant(
            contest_id=contest.id,
            org_id=contest.org_id,
            user_id=user_id,
            enrolled_via=fallback_via,
            participation_status=ParticipationStatus.ACTIVE.value,
            joined_at=now,
            updated_at=now,
        )
        db.add(participant)
        db.flush()

    subs_stmt = (
        select(Submission)
        .where(
            Submission.context_type == "contest",
            Submission.context_id == contest.id,
            Submission.user_id == user_id,
            Submission.is_terminal.is_(True),
        )
        .order_by(Submission.created_at.asc(), Submission.id.asc())
    )
    if is_mysql_session(db):
        subs_stmt = subs_stmt.with_for_update(read=True)
    terminal_subs = db.execute(subs_stmt).scalars().all()

    records = [
        ContestSubmissionRecord(
            submission_id=sub.id,
            problem_id=sub.problem_id,
            verdict=sub.verdict,
            raw_score=sub.raw_score,
            judge_max_score=sub.max_score,
            created_at=sub.created_at,
            is_terminal=bool(sub.is_terminal),
        )
        for sub in terminal_subs
    ]
    freeze_at = compute_freeze_at(
        end_at=contest.end_at,
        freeze_minutes_before_end=int(contest.freeze_minutes_before_end),
    )
    dual = evaluate_participant_dual_view(
        contest.scoring_mode,
        specs,
        records,
        start_at=contest.start_at,
        end_at=contest.end_at,
        freeze_at=freeze_at,
    )

    if dual.live.submission_count > 0:
        participant.participation_status = ParticipationStatus.ACTIVE.value
    elif contest.status == ContestStatus.FINALIZED.value:
        participant.participation_status = ParticipationStatus.ABSENT.value
    else:
        participant.participation_status = ParticipationStatus.ENROLLED.value

    participant.submission_count = dual.live.submission_count
    participant.score = dual.live.score
    participant.solved_count = dual.live.solved_count
    participant.penalty = dual.live.penalty
    participant.last_effective_at = dual.live.last_effective_at
    participant.problem_states_json = dual.problem_states_to_json()
    participant.updated_at = now

    if bump_standings_version:
        contest.standings_version = int(contest.standings_version) + 1
        contest.updated_at = now

    return int(contest.standings_version)
