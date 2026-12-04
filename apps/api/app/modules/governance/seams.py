from __future__ import annotations

import datetime as dt

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from app.models.assignment import Assignment, AssignmentProblem
from app.models.org_user import User
from app.models.submission import Submission


def is_problem_in_active_contest(db: Session, problem_id: int) -> bool:
    return False


def get_hidden_active_contest_ids(
    db: Session,
    org_id: int,
    now: dt.datetime | None = None,
) -> set[int]:
    return set()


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
    return bool(db.execute(select(exists(assignment_ref))).scalar())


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
