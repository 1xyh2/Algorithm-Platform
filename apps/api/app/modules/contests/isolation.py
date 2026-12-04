from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.models.contest import Contest
from app.models.submission import Submission
from app.modules.contests.scoring import ContestStatus

logger = logging.getLogger(__name__)


def _is_missing_table_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "1146" in msg or "no such table" in msg or "doesn't exist" in msg


def get_unfinalized_contest_ids(
    db: Session,
    *,
    org_id: int | None = None,
) -> set[int]:
    stmt = select(Contest.id).where(Contest.status != ContestStatus.FINALIZED.value)
    if org_id is not None:
        stmt = stmt.where(Contest.org_id == org_id)
    try:
        rows = db.execute(stmt).scalars().all()
    except (OperationalError, ProgrammingError) as exc:
        if _is_missing_table_error(exc):
            return set()
        raise
    return {int(cid) for cid in rows}


def active_contest_submission_exclusion_clause(
    unfinalized_contest_ids: Iterable[int],
) -> Any | None:
    ids = sorted({int(cid) for cid in unfinalized_contest_ids})
    if not ids:
        return None
    return or_(
        Submission.context_type != "contest",
        Submission.context_id.is_(None),
        Submission.context_id.not_in(ids),
    )
