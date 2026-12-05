from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.clock import normalize_utc_naive
from app.models.assignment import Assignment, AssignmentProblem, AssignmentTarget
from app.models.classroom import Classroom, ClassStudent
from app.models.org_user import utc_now
from app.models.problem import Problem
from app.models.submission import UserProblemStatus
from app.modules.assignments.domain import (
    AssignmentStatus,
    AssignmentTargetType,
    compute_assignment_progress,
    derive_assignment_cell_status,
)


@dataclass(frozen=True)
class StudentAssignmentProgressItemData:
    assignment_id: int
    title: str
    due_at: dt.datetime | None
    hard_deadline: bool
    is_overdue: bool
    completed_on_time: int
    completed_late: int
    total_problems: int
    completion_rate: float


def _is_problem_student_visible_in_org(problem: Problem, org_id: int) -> bool:
    if problem.visibility == "platform_public":
        return True
    return problem.visibility == "org_only" and problem.origin_org_id == org_id


def _student_enrolled_class_ids(db: Session, *, org_id: int, student_id: int) -> list[int]:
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
    return [int(cid) for cid in rows]


def _student_target_match_clause(student_id: int, enrolled_class_ids: Sequence[int]):
    target_conditions = [
        (AssignmentTarget.target_type == AssignmentTargetType.STUDENT.value)
        & (AssignmentTarget.student_id == student_id)
    ]
    if enrolled_class_ids:
        target_conditions.append(
            (AssignmentTarget.target_type == AssignmentTargetType.CLASS.value)
            & (AssignmentTarget.class_id.in_(enrolled_class_ids))
        )
    return exists(
        select(AssignmentTarget.id).where(
            AssignmentTarget.assignment_id == Assignment.id,
            or_(*target_conditions),
        )
    )


def compute_student_assignment_progress_summaries(
    db: Session,
    *,
    org_id: int,
    student_id: int,
    now_utc: dt.datetime | None = None,
    allowed_class_ids: set[int] | None = None,
    limit: int | None = 20,
) -> list[StudentAssignmentProgressItemData]:
    enrolled_class_ids = _student_enrolled_class_ids(db, org_id=org_id, student_id=student_id)
    stmt = (
        select(Assignment)
        .options(
            selectinload(Assignment.problem_links).selectinload(AssignmentProblem.problem),
            selectinload(Assignment.targets),
        )
        .where(
            Assignment.org_id == org_id,
            Assignment.status == AssignmentStatus.PUBLISHED.value,
            _student_target_match_clause(student_id, enrolled_class_ids),
        )
        .order_by(
            Assignment.due_at.is_(None).asc(),
            Assignment.due_at.asc(),
            Assignment.published_at.desc(),
            Assignment.id.desc(),
        )
    )
    assignments = db.execute(stmt).scalars().all()
    if not assignments:
        return []

    now = normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())

    filtered_assignments: list[Assignment] = []
    for asgn in assignments:
        if allowed_class_ids is not None:
            class_target_ids = {
                int(t.class_id)
                for t in asgn.targets
                if t.target_type == AssignmentTargetType.CLASS.value and t.class_id is not None
            }
            if class_target_ids and not (class_target_ids & allowed_class_ids):
                continue
        filtered_assignments.append(asgn)

    if not filtered_assignments:
        return []

    def _assignment_sort_key(asgn: Assignment) -> tuple[int, float, float, int]:
        published_ts = (
            normalize_utc_naive(asgn.published_at).timestamp()
            if asgn.published_at is not None
            else 0.0
        )
        if asgn.due_at is None:
            return (2, -published_ts, 0.0, -int(asgn.id))
        due_naive = normalize_utc_naive(asgn.due_at)
        due_ts = due_naive.timestamp()
        if now <= due_naive:
            return (0, due_ts, -published_ts, -int(asgn.id))
        if not bool(asgn.hard_deadline):
            return (1, -due_ts, -published_ts, -int(asgn.id))
        return (3, -due_ts, -published_ts, -int(asgn.id))

    filtered_assignments.sort(key=_assignment_sort_key)
    if limit is not None:
        filtered_assignments = filtered_assignments[:limit]

    all_problem_ids = sorted(
        {link.problem_id for asgn in filtered_assignments for link in asgn.problem_links}
    )
    status_map: dict[tuple[int, int], UserProblemStatus] = {}
    if all_problem_ids:
        status_rows = (
            db.execute(
                select(UserProblemStatus).where(
                    UserProblemStatus.user_id == student_id,
                    UserProblemStatus.problem_id.in_(all_problem_ids),
                )
            )
            .scalars()
            .all()
        )
        status_map = {(int(row.user_id), int(row.problem_id)): row for row in status_rows}

    items: list[StudentAssignmentProgressItemData] = []
    for asgn in filtered_assignments:
        visible_links = [
            link
            for link in asgn.problem_links
            if link.problem.status == "published"
            and _is_problem_student_visible_in_org(link.problem, org_id)
        ]
        cell_statuses = [
            derive_assignment_cell_status(
                status_map.get((student_id, link.problem_id)),
                published_at=asgn.published_at,
                due_at=asgn.due_at,
                hard_deadline=bool(asgn.hard_deadline),
            )
            for link in visible_links
        ]
        progress = compute_assignment_progress(cell_statuses)
        is_overdue = asgn.due_at is not None and now > normalize_utc_naive(asgn.due_at)
        items.append(
            StudentAssignmentProgressItemData(
                assignment_id=asgn.id,
                title=asgn.title,
                due_at=asgn.due_at,
                hard_deadline=bool(asgn.hard_deadline),
                is_overdue=is_overdue,
                completed_on_time=progress.completed_on_time,
                completed_late=progress.completed_late,
                total_problems=progress.total_problems,
                completion_rate=progress.completion_rate,
            )
        )
    return items
