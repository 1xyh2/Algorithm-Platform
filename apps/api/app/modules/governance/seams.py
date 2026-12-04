from __future__ import annotations

import datetime as dt

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from app.core.clock import normalize_utc_naive
from app.models.assignment import Assignment, AssignmentProblem
from app.models.contest import Contest, ContestProblem
from app.models.org_user import User, utc_now
from app.models.problem import Problem, TestBundle
from app.models.submission import Submission
from app.modules.orgs.quotas import is_mysql_session


def _resolve_now(now_utc: dt.datetime | None) -> dt.datetime:
    return normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())


def is_problem_in_active_contest(
    db: Session,
    problem_id: int,
    *,
    include_scheduled: bool = False,
    now_utc: dt.datetime | None = None,
) -> bool:
    now = _resolve_now(now_utc)
    if include_scheduled:
        phase_clause = or_(
            Contest.status == "running",
            and_(
                Contest.status.in_(("scheduled", "running")),
                Contest.end_at > now,
            ),
        )
    else:
        phase_clause = or_(
            Contest.status == "running",
            and_(
                Contest.status == "scheduled",
                Contest.start_at <= now,
                Contest.end_at > now,
            ),
        )

    stmt = (
        select(ContestProblem.id)
        .join(Contest, Contest.id == ContestProblem.contest_id)
        .where(
            ContestProblem.problem_id == problem_id,
            phase_clause,
        )
        .limit(1)
    )
    if is_mysql_session(db):
        stmt = stmt.with_for_update(read=True)
    return db.execute(stmt).scalar_one_or_none() is not None


def get_hidden_active_contest_ids(
    db: Session,
    org_id: int,
    now: dt.datetime | None = None,
) -> set[int]:
    resolved_now = _resolve_now(now)
    rows = (
        db.execute(
            select(Contest.id).where(
                Contest.org_id == org_id,
                or_(
                    Contest.status == "running",
                    and_(
                        Contest.status == "scheduled",
                        Contest.start_at <= resolved_now,
                        Contest.end_at > resolved_now,
                    ),
                ),
            )
        )
        .scalars()
        .all()
    )
    return {int(cid) for cid in rows}


def has_cross_org_phase2_references(
    db: Session,
    problem_id: int,
    origin_org_id: int | None,
) -> bool:
    assignment_ref = (
        select(AssignmentProblem.assignment_id)
        .join(Assignment, Assignment.id == AssignmentProblem.assignment_id)
        .where(AssignmentProblem.problem_id == problem_id)
    )
    if origin_org_id is not None:
        assignment_ref = assignment_ref.where(Assignment.org_id != origin_org_id)
    assignment_ref = assignment_ref.limit(1)
    if is_mysql_session(db):
        assignment_ref = assignment_ref.with_for_update(read=True)
    if db.execute(assignment_ref).scalar_one_or_none() is not None:
        return True

    contest_ref = (
        select(ContestProblem.id)
        .join(Contest, Contest.id == ContestProblem.contest_id)
        .where(ContestProblem.problem_id == problem_id)
    )
    if origin_org_id is not None:
        contest_ref = contest_ref.where(Contest.org_id != origin_org_id)
    contest_ref = contest_ref.limit(1)
    if is_mysql_session(db):
        contest_ref = contest_ref.with_for_update(read=True)
    return db.execute(contest_ref).scalar_one_or_none() is not None


def has_cross_org_problem_references(
    db: Session,
    problem_id: int,
    origin_org_id: int | None,
) -> bool:
    stmt = (
        select(Submission.id)
        .join(User, User.id == Submission.user_id)
        .where(Submission.problem_id == problem_id)
    )
    if origin_org_id is None:
        stmt = stmt.where(
            or_(User.org_id.is_not(None), Submission.org_id.is_not(None))
        )
    else:
        stmt = stmt.where(
            or_(
                User.org_id.is_(None),
                User.org_id != origin_org_id,
                and_(
                    Submission.org_id.is_not(None),
                    Submission.org_id != origin_org_id,
                ),
            )
        )
    if db.execute(stmt.limit(1)).scalar_one_or_none() is not None:
        return True
    return bool(has_cross_org_phase2_references(db, problem_id, origin_org_id))


def is_test_bundle_gc_exempt(
    db: Session,
    bundle_id: str,
    version: int,
) -> bool:
    active_stmt = (
        select(Problem.id)
        .join(TestBundle, TestBundle.id == Problem.active_test_bundle_id)
        .where(
            TestBundle.bundle_id == bundle_id,
            TestBundle.version == version,
        )
    )
    if bool(db.execute(select(exists(active_stmt))).scalar()):
        return True

    pinned_stmt = select(ContestProblem.id).where(
        ContestProblem.pinned_bundle_id == bundle_id,
        ContestProblem.pinned_bundle_version == version,
    )
    return bool(db.execute(select(exists(pinned_stmt))).scalar())
