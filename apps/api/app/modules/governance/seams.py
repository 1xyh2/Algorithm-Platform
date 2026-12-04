from __future__ import annotations

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models.org_user import User
from app.models.submission import Submission


def is_problem_in_active_contest(db: Session, problem_id: int) -> bool:
    return False


def has_cross_org_phase2_references(
    db: Session,
    problem_id: int,
    origin_org_id: int | None,
) -> bool:
    return False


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
