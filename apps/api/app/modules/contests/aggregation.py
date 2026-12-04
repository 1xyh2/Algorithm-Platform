from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.contest import Contest, ContestParticipant, ContestProblem
from app.models.submission import Submission
from app.modules.contests.scoring import (
    ContestProblemSpec,
    ContestSubmissionRecord,
    EnrolledVia,
    EnrollmentMode,
    ParticipationStatus,
    evaluate_participant_submissions,
)
from app.modules.orgs.quotas import is_mysql_session


def refresh_contest_participant_score(
    db: Session,
    *,
    contest_id: int,
    user_id: int,
    now: dt.datetime,
) -> None:
    contest_stmt = (
        select(Contest)
        .where(Contest.id == contest_id)
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        contest_stmt = contest_stmt.with_for_update(read=True)
    contest = db.execute(contest_stmt).scalar_one_or_none()
    if contest is None:
        return

    cp_rows = (
        db.execute(
            select(ContestProblem)
            .where(ContestProblem.contest_id == contest.id)
            .order_by(ContestProblem.sort_order.asc(), ContestProblem.id.asc())
        )
        .scalars()
        .all()
    )
    if not cp_rows:
        return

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

    specs = [
        ContestProblemSpec(
            problem_id=cp.problem_id,
            label=cp.label,
            max_score=int(cp.max_score),
            wrong_penalty=int(cp.wrong_penalty),
        )
        for cp in cp_rows
    ]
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
    result = evaluate_participant_submissions(
        contest.scoring_mode,
        specs,
        records,
        start_at=contest.start_at,
        end_at=contest.end_at,
    )

    participant.participation_status = ParticipationStatus.ACTIVE.value
    participant.submission_count = result.submission_count
    participant.score = result.score
    participant.solved_count = result.solved_count
    participant.penalty = result.penalty
    participant.last_effective_at = result.last_effective_at
    participant.problem_states_json = result.problem_states_to_json()
    participant.updated_at = now
