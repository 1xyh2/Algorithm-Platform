from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import cast

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.clock import normalize_optional_utc_naive, normalize_utc_naive
from app.models.assignment import Assignment, AssignmentProblem, AssignmentTarget
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.org_user import User, utc_now
from app.models.problem import Problem
from app.models.submission import Submission, UserProblemStatus
from app.modules.assignments.domain import (
    AssignmentCellStatus,
    AssignmentStatus,
    AssignmentTargetType,
    CsvAssignmentCellData,
    CsvAssignmentProblemColumn,
    CsvAssignmentStudentRow,
    compute_assignment_progress,
    derive_assignment_cell_status,
    iter_assignment_matrix_csv,
)
from app.modules.assignments.schemas import (
    AssignmentCellSubmissionsResponse,
    AssignmentClassTargetResponse,
    AssignmentCreateRequest,
    AssignmentMatrixCellResponse,
    AssignmentMatrixHeaderResponse,
    AssignmentMatrixProblemSummaryResponse,
    AssignmentMatrixResponse,
    AssignmentMatrixStudentRowResponse,
    AssignmentMatrixSummaryResponse,
    AssignmentProblemItemResponse,
    AssignmentStudentTargetResponse,
    AssignmentTargetsResponse,
    AssignmentUpdateRequest,
    StudentAssignmentDetailResponse,
    StudentAssignmentListResponse,
    StudentAssignmentProblemResponse,
    StudentAssignmentProgressResponse,
    StudentAssignmentSummaryResponse,
    TeachAssignmentDetailResponse,
    TeachAssignmentListResponse,
    TeachAssignmentSummaryResponse,
)
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import assert_same_org_or_404
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role, UserStatus
from app.modules.governance import seams as governance_seams
from app.modules.orgs.schemas import ClassStatus
from app.modules.orgs.service import get_authorized_teach_class
from app.modules.problems.schemas import ProblemDifficulty, ProblemStatus, ProblemVisibility
from app.modules.problems.service import _choose_primary_statement, can_view_problem
from app.modules.submissions.service import can_view_submission, submission_to_detail


@dataclass(frozen=True)
class _ResolvedStudentEntry:
    user: User
    class_ids: tuple[int, ...]
    class_names: tuple[str, ...]


def _effective_now(now_utc: dt.datetime | None) -> dt.datetime:
    return normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())


def _problem_primary_title(problem: Problem) -> str:
    primary = _choose_primary_statement(problem.statements)
    return primary.title if primary is not None else problem.problem_code


def _is_problem_student_visible_in_org(problem: Problem, org_id: int) -> bool:
    if problem.visibility == "platform_public":
        return True
    return problem.visibility == "org_only" and problem.origin_org_id == org_id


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


def _load_assignment_with_relations(
    db: Session,
    assignment_id: int,
    *,
    for_update: bool = False,
) -> Assignment | None:
    stmt = (
        select(Assignment)
        .options(
            selectinload(Assignment.creator),
            selectinload(Assignment.problem_links)
            .selectinload(AssignmentProblem.problem)
            .selectinload(Problem.statements),
            selectinload(Assignment.targets).selectinload(AssignmentTarget.classroom),
            selectinload(Assignment.targets).selectinload(AssignmentTarget.student),
        )
        .where(Assignment.id == assignment_id)
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def _assert_teach_assignment_access(
    db: Session,
    scoped: OrgScopedAuthContext,
    assignment: Assignment,
    *,
    require_write: bool = False,
    for_update: bool = False,
) -> set[int]:
    assert_same_org_or_404(assignment.org_id, scoped.org_id)
    if scoped.actor_user.role != Role.TEACHER:
        return set()

    teacher_class_ids = _get_teacher_class_ids(db, scoped)
    if for_update:
        target_class_rows = (
            db.execute(
                select(AssignmentTarget.class_id)
                .where(
                    AssignmentTarget.assignment_id == assignment.id,
                    AssignmentTarget.target_type == AssignmentTargetType.CLASS.value,
                    AssignmentTarget.class_id.is_not(None),
                )
                .with_for_update()
            )
            .scalars()
            .all()
        )
        target_class_ids = {int(cid) for cid in target_class_rows if cid is not None}
    else:
        target_class_ids = {
            int(t.class_id)
            for t in assignment.targets
            if t.target_type == AssignmentTargetType.CLASS.value and t.class_id is not None
        }
    is_creator = assignment.created_by == scoped.actor_user.id

    if target_class_ids:
        if not require_write:
            if bool(target_class_ids & teacher_class_ids):
                return teacher_class_ids
            raise ApiError(403, "FORBIDDEN", "You are not authorized to access this assignment")
        if target_class_ids.issubset(teacher_class_ids):
            return teacher_class_ids
        raise ApiError(
            403,
            "FORBIDDEN",
            "You cannot modify an assignment targeting classes you are not assigned to",
        )

    if is_creator and assignment.status in (
        AssignmentStatus.DRAFT.value,
        AssignmentStatus.ARCHIVED.value,
    ):
        return teacher_class_ids

    if not require_write:
        raise ApiError(403, "FORBIDDEN", "You are not authorized to access this assignment")
    raise ApiError(403, "FORBIDDEN", "You are not authorized to modify this assignment")


def _get_authorized_teach_assignment(
    db: Session,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
    *,
    require_write: bool = False,
    for_update: bool = False,
) -> tuple[Assignment, set[int]]:
    assignment = _load_assignment_with_relations(db, assignment_id, for_update=for_update)
    if assignment is None:
        raise ApiError(404, "NOT_FOUND", "Assignment not found")
    teacher_class_ids = _assert_teach_assignment_access(
        db,
        scoped,
        assignment,
        require_write=require_write,
        for_update=for_update,
    )
    return assignment, teacher_class_ids


def _resolve_target_students(
    db: Session,
    *,
    org_id: int,
    targets: Sequence[AssignmentTarget],
    restrict_class_ids: set[int] | None = None,
    include_direct_students: bool = True,
    filter_class_id: int | None = None,
) -> list[_ResolvedStudentEntry]:
    class_target_ids = [
        int(t.class_id)
        for t in targets
        if t.target_type == AssignmentTargetType.CLASS.value and t.class_id is not None
    ]
    if restrict_class_ids is not None:
        class_target_ids = [cid for cid in class_target_ids if cid in restrict_class_ids]

    student_target_ids = (
        [
            int(t.student_id)
            for t in targets
            if t.target_type == AssignmentTargetType.STUDENT.value and t.student_id is not None
        ]
        if include_direct_students
        else []
    )

    users_by_id: dict[int, User] = {}

    if class_target_ids:
        class_member_rows = db.execute(
            select(User)
            .join(ClassStudent, ClassStudent.student_id == User.id)
            .join(Classroom, Classroom.id == ClassStudent.class_id)
            .where(
                ClassStudent.org_id == org_id,
                Classroom.org_id == org_id,
                ClassStudent.class_id.in_(class_target_ids),
                User.org_id == org_id,
                User.role == Role.STUDENT.value,
                User.status == UserStatus.ACTIVE.value,
            )
        ).scalars().all()
        for user in class_member_rows:
            users_by_id[user.id] = user

    if student_target_ids:
        direct_users = db.execute(
            select(User).where(
                User.org_id == org_id,
                User.id.in_(student_target_ids),
                User.role == Role.STUDENT.value,
                User.status == UserStatus.ACTIVE.value,
            )
        ).scalars().all()
        for user in direct_users:
            users_by_id[user.id] = user

    if not users_by_id:
        return []

    resolved_ids = list(users_by_id.keys())
    enroll_rows = db.execute(
        select(ClassStudent.student_id, Classroom.id, Classroom.name)
        .join(Classroom, Classroom.id == ClassStudent.class_id)
        .where(
            ClassStudent.org_id == org_id,
            Classroom.org_id == org_id,
            ClassStudent.student_id.in_(resolved_ids),
        )
        .order_by(Classroom.name.asc(), Classroom.id.asc())
    ).all()

    class_ids_by_student: dict[int, list[int]] = defaultdict(list)
    class_names_by_student: dict[int, list[str]] = defaultdict(list)
    for sid, cid, cname in enroll_rows:
        if restrict_class_ids is not None and int(cid) not in restrict_class_ids:
            continue
        class_ids_by_student[int(sid)].append(int(cid))
        class_names_by_student[int(sid)].append(str(cname))

    entries: list[_ResolvedStudentEntry] = []
    for uid, user in users_by_id.items():
        cids = tuple(class_ids_by_student.get(uid, ()))
        if filter_class_id is not None and filter_class_id not in cids:
            continue
        entries.append(
            _ResolvedStudentEntry(
                user=user,
                class_ids=cids,
                class_names=tuple(class_names_by_student.get(uid, ())),
            )
        )

    entries.sort(key=lambda entry: (entry.user.username.lower(), entry.user.id))
    return entries


def _compute_teacher_matrix_scope(
    scoped: OrgScopedAuthContext,
    assignment: Assignment,
    teacher_class_ids: set[int],
) -> tuple[set[int] | None, bool]:
    if scoped.actor_user.role != Role.TEACHER:
        return None, True
    target_class_ids = {
        int(t.class_id)
        for t in assignment.targets
        if t.target_type == AssignmentTargetType.CLASS.value and t.class_id is not None
    }
    if target_class_ids:
        if target_class_ids.issubset(teacher_class_ids):
            return None, True
        return teacher_class_ids, False
    return teacher_class_ids, bool(teacher_class_ids)


def _assignment_targets_to_response(
    assignment: Assignment,
    *,
    restrict_class_ids: set[int] | None = None,
    include_direct_students: bool = True,
) -> AssignmentTargetsResponse:
    classes: list[AssignmentClassTargetResponse] = []
    students: list[AssignmentStudentTargetResponse] = []
    for target in assignment.targets:
        if target.target_type == AssignmentTargetType.CLASS.value and target.classroom is not None:
            if restrict_class_ids is not None and target.classroom.id not in restrict_class_ids:
                continue
            classes.append(
                AssignmentClassTargetResponse(
                    class_id=target.classroom.id,
                    class_name=target.classroom.name,
                    status=target.classroom.status,
                )
            )
        elif (
            include_direct_students
            and target.target_type == AssignmentTargetType.STUDENT.value
            and target.student is not None
        ):
            students.append(
                AssignmentStudentTargetResponse(
                    student_id=target.student.id,
                    username=target.student.username,
                    display_name=target.student.display_name,
                    status=target.student.status,
                )
            )
    classes.sort(key=lambda item: (item.class_name.lower(), item.class_id))
    students.sort(key=lambda item: (item.username.lower(), item.student_id))
    return AssignmentTargetsResponse(classes=classes, students=students)


def _assignment_problems_to_response(assignment: Assignment) -> list[AssignmentProblemItemResponse]:
    ordered_links = sorted(assignment.problem_links, key=lambda link: (link.sort_order, link.problem_id))
    return [
        AssignmentProblemItemResponse(
            problem_id=link.problem_id,
            problem_code=link.problem.problem_code,
            title=_problem_primary_title(link.problem),
            difficulty=cast(ProblemDifficulty, link.problem.difficulty),
            status=cast(ProblemStatus, link.problem.status),
            visibility=cast(ProblemVisibility, link.problem.visibility),
            sort_order=link.sort_order,
        )
        for link in ordered_links
    ]


def _build_teach_assignment_detail(
    db: Session,
    scoped: OrgScopedAuthContext,
    assignment: Assignment,
    *,
    teacher_class_ids: set[int],
) -> TeachAssignmentDetailResponse:
    restrict_class_ids, include_direct = _compute_teacher_matrix_scope(
        scoped,
        assignment,
        teacher_class_ids,
    )
    resolved_students = _resolve_target_students(
        db,
        org_id=assignment.org_id,
        targets=assignment.targets,
        restrict_class_ids=restrict_class_ids,
        include_direct_students=include_direct,
    )
    targets_resp = _assignment_targets_to_response(
        assignment,
        restrict_class_ids=restrict_class_ids,
        include_direct_students=include_direct,
    )
    problems_resp = _assignment_problems_to_response(assignment)
    return TeachAssignmentDetailResponse(
        id=assignment.id,
        org_id=assignment.org_id,
        title=assignment.title,
        description=assignment.description,
        created_by=assignment.created_by,
        created_by_username=assignment.creator.username,
        created_by_display_name=assignment.creator.display_name,
        status=AssignmentStatus(assignment.status),
        published_at=assignment.published_at,
        due_at=assignment.due_at,
        hard_deadline=bool(assignment.hard_deadline),
        problem_count=len(problems_resp),
        target_class_count=len(targets_resp.classes),
        target_student_count=len(targets_resp.students),
        target_classes=targets_resp.classes,
        resolved_student_count=len(resolved_students),
        created_at=assignment.created_at,
        updated_at=assignment.updated_at,
        problems=problems_resp,
        targets=targets_resp,
    )


def _validate_and_replace_problems(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment: Assignment,
    problem_ids: Sequence[int],
    now: dt.datetime,
) -> None:
    if len(set(problem_ids)) != len(problem_ids):
        raise ApiError(422, "DUPLICATE_PROBLEM_ID", "Assignment problem list must not contain duplicates")

    if assignment.status == AssignmentStatus.PUBLISHED.value and not problem_ids:
        raise ApiError(
            422,
            "ASSIGNMENT_NO_PROBLEMS",
            "Published assignment must contain at least one published problem",
        )

    problems_by_id: dict[int, Problem] = {}
    if problem_ids:
        loaded = (
            db.execute(
                select(Problem)
                .options(selectinload(Problem.statements))
                .where(Problem.id.in_(problem_ids))
            )
            .scalars()
            .all()
        )
        problems_by_id = {prob.id: prob for prob in loaded}

    for pid in problem_ids:
        prob = problems_by_id.get(pid)
        if prob is None or not can_view_problem(scoped.auth, prob):
            raise ApiError(404, "PROBLEM_NOT_FOUND", f"Problem {pid} not found")
        if assignment.status == AssignmentStatus.PUBLISHED.value:
            if prob.status != "published":
                raise ApiError(
                    422,
                    "PROBLEM_NOT_PUBLISHED",
                    f"Problem {prob.problem_code} must be published to appear in a published assignment",
                    extra={"invalid_problem_ids": [prob.id]},
                )
            if not _is_problem_student_visible_in_org(prob, scoped.org_id):
                raise ApiError(
                    422,
                    "PROBLEM_NOT_VISIBLE",
                    f"Problem {prob.problem_code} is not visible to organization students",
                    extra={"invalid_problem_ids": [prob.id]},
                )

    existing_links = {
        link.problem_id: link
        for link in db.execute(
            select(AssignmentProblem).where(AssignmentProblem.assignment_id == assignment.id)
        )
        .scalars()
        .all()
    }
    desired_set = set(problem_ids)
    for pid, link in existing_links.items():
        if pid not in desired_set:
            db.delete(link)
    db.flush()

    for sort_order, pid in enumerate(problem_ids):
        existing = existing_links.get(pid)
        if existing is not None:
            existing.sort_order = sort_order
        else:
            db.add(
                AssignmentProblem(
                    assignment_id=assignment.id,
                    problem_id=pid,
                    sort_order=sort_order,
                    created_at=now,
                )
            )


def _validate_and_replace_targets(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment: Assignment,
    class_ids: Sequence[int],
    student_ids: Sequence[int],
    now: dt.datetime,
) -> None:
    unique_class_ids = list(dict.fromkeys(int(cid) for cid in class_ids))
    unique_student_ids = list(dict.fromkeys(int(sid) for sid in student_ids))

    for cid in unique_class_ids:
        cls = get_authorized_teach_class(db, scoped, cid)
        if cls.status != ClassStatus.ACTIVE.value:
            raise ApiError(
                422,
                "CLASS_ARCHIVED",
                f"Cannot target archived class '{cls.name}'",
            )

    for sid in unique_student_ids:
        student = db.get(User, sid)
        if student is None:
            raise ApiError(404, "NOT_FOUND", "Student not found")
        assert_same_org_or_404(student.org_id, scoped.org_id)
        if student.role != Role.STUDENT.value:
            raise ApiError(
                422,
                "INVALID_TARGET_STUDENT",
                "Individual assignment targets must be student accounts",
            )
        if student.status != UserStatus.ACTIVE.value:
            raise ApiError(
                422,
                "STUDENT_DISABLED",
                "Cannot target a disabled student account",
            )

    existing_targets = (
        db.execute(
            select(AssignmentTarget).where(AssignmentTarget.assignment_id == assignment.id)
        )
        .scalars()
        .all()
    )
    existing_by_key: dict[tuple[str, int], AssignmentTarget] = {}
    for target in existing_targets:
        ref_id = target.class_id if target.target_type == AssignmentTargetType.CLASS.value else target.student_id
        if ref_id is not None:
            existing_by_key[(target.target_type, int(ref_id))] = target

    desired_keys: set[tuple[str, int]] = set()
    for cid in unique_class_ids:
        desired_keys.add((AssignmentTargetType.CLASS.value, cid))
    for sid in unique_student_ids:
        desired_keys.add((AssignmentTargetType.STUDENT.value, sid))

    for key, target in existing_by_key.items():
        if key not in desired_keys:
            db.delete(target)
    db.flush()

    for cid in unique_class_ids:
        if (AssignmentTargetType.CLASS.value, cid) not in existing_by_key:
            db.add(
                AssignmentTarget(
                    assignment_id=assignment.id,
                    org_id=scoped.org_id,
                    target_type=AssignmentTargetType.CLASS.value,
                    class_id=cid,
                    student_id=None,
                    created_at=now,
                )
            )
    for sid in unique_student_ids:
        if (AssignmentTargetType.STUDENT.value, sid) not in existing_by_key:
            db.add(
                AssignmentTarget(
                    assignment_id=assignment.id,
                    org_id=scoped.org_id,
                    target_type=AssignmentTargetType.STUDENT.value,
                    class_id=None,
                    student_id=sid,
                    created_at=now,
                )
            )


def create_assignment(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    payload: AssignmentCreateRequest,
    now_utc: dt.datetime | None = None,
) -> TeachAssignmentDetailResponse:
    now = _effective_now(now_utc)
    assignment = Assignment(
        org_id=scoped.org_id,
        title=payload.title,
        description=payload.description,
        created_by=scoped.actor_user.id,
        status=AssignmentStatus.DRAFT.value,
        published_at=None,
        due_at=normalize_optional_utc_naive(payload.due_at),
        hard_deadline=bool(payload.hard_deadline),
        created_at=now,
        updated_at=now,
    )
    db.add(assignment)
    db.flush()

    if payload.problem_ids is not None:
        _validate_and_replace_problems(
            db,
            scoped=scoped,
            assignment=assignment,
            problem_ids=payload.problem_ids,
            now=now,
        )

    if payload.class_ids is not None or payload.student_ids is not None:
        _validate_and_replace_targets(
            db,
            scoped=scoped,
            assignment=assignment,
            class_ids=payload.class_ids or (),
            student_ids=payload.student_ids or (),
            now=now,
        )

    db.commit()
    loaded = _load_assignment_with_relations(db, assignment.id)
    assert loaded is not None
    teacher_class_ids = _get_teacher_class_ids(db, scoped)
    return _build_teach_assignment_detail(db, scoped, loaded, teacher_class_ids=teacher_class_ids)


def list_teach_assignments(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    status_filter: AssignmentStatus | None = None,
    class_id: int | None = None,
) -> TeachAssignmentListResponse:
    teacher_class_ids = _get_teacher_class_ids(db, scoped)

    if class_id is not None:
        get_authorized_teach_class(db, scoped, class_id)

    stmt = (
        select(Assignment)
        .options(
            selectinload(Assignment.creator),
            selectinload(Assignment.problem_links),
            selectinload(Assignment.targets).selectinload(AssignmentTarget.classroom),
            selectinload(Assignment.targets).selectinload(AssignmentTarget.student),
        )
        .where(Assignment.org_id == scoped.org_id)
        .order_by(Assignment.created_at.desc(), Assignment.id.desc())
    )
    if status_filter is not None:
        stmt = stmt.where(Assignment.status == status_filter.value)

    if class_id is not None:
        class_target_exists = exists(
            select(AssignmentTarget.id).where(
                AssignmentTarget.assignment_id == Assignment.id,
                AssignmentTarget.target_type == AssignmentTargetType.CLASS.value,
                AssignmentTarget.class_id == class_id,
            )
        )
        stmt = stmt.where(class_target_exists)

    if scoped.actor_user.role == Role.TEACHER:
        any_class_target_exists = exists(
            select(AssignmentTarget.id).where(
                AssignmentTarget.assignment_id == Assignment.id,
                AssignmentTarget.target_type == AssignmentTargetType.CLASS.value,
            )
        )
        own_untargeted_draft = and_(
            Assignment.created_by == scoped.actor_user.id,
            Assignment.status.in_(
                [AssignmentStatus.DRAFT.value, AssignmentStatus.ARCHIVED.value]
            ),
            ~any_class_target_exists,
        )
        if teacher_class_ids:
            teacher_target_exists = exists(
                select(AssignmentTarget.id).where(
                    AssignmentTarget.assignment_id == Assignment.id,
                    AssignmentTarget.target_type == AssignmentTargetType.CLASS.value,
                    AssignmentTarget.class_id.in_(teacher_class_ids),
                )
            )
            stmt = stmt.where(or_(teacher_target_exists, own_untargeted_draft))
        else:
            stmt = stmt.where(own_untargeted_draft)

    assignments = db.execute(stmt).scalars().all()
    items: list[TeachAssignmentSummaryResponse] = []
    for asgn in assignments:
        restrict_class_ids, include_direct = _compute_teacher_matrix_scope(
            scoped,
            asgn,
            teacher_class_ids,
        )
        targets_resp = _assignment_targets_to_response(
            asgn,
            restrict_class_ids=restrict_class_ids,
            include_direct_students=include_direct,
        )
        resolved = _resolve_target_students(
            db,
            org_id=asgn.org_id,
            targets=asgn.targets,
            restrict_class_ids=restrict_class_ids,
            include_direct_students=include_direct,
        )
        items.append(
            TeachAssignmentSummaryResponse(
                id=asgn.id,
                org_id=asgn.org_id,
                title=asgn.title,
                description=asgn.description,
                created_by=asgn.created_by,
                created_by_username=asgn.creator.username,
                created_by_display_name=asgn.creator.display_name,
                status=AssignmentStatus(asgn.status),
                published_at=asgn.published_at,
                due_at=asgn.due_at,
                hard_deadline=bool(asgn.hard_deadline),
                problem_count=len(asgn.problem_links),
                target_class_count=len(targets_resp.classes),
                target_student_count=len(targets_resp.students),
                target_classes=targets_resp.classes,
                resolved_student_count=len(resolved),
                created_at=asgn.created_at,
                updated_at=asgn.updated_at,
            )
        )
    return TeachAssignmentListResponse(items=items)


def get_teach_assignment_detail(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
) -> TeachAssignmentDetailResponse:
    assignment, teacher_class_ids = _get_authorized_teach_assignment(
        db,
        scoped,
        assignment_id,
        require_write=False,
    )
    return _build_teach_assignment_detail(
        db,
        scoped,
        assignment,
        teacher_class_ids=teacher_class_ids,
    )


def update_assignment(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
    payload: AssignmentUpdateRequest,
    now_utc: dt.datetime | None = None,
) -> TeachAssignmentDetailResponse:
    assignment, teacher_class_ids = _get_authorized_teach_assignment(
        db,
        scoped,
        assignment_id,
        require_write=True,
    )
    if assignment.status == AssignmentStatus.ARCHIVED.value:
        raise ApiError(409, "ASSIGNMENT_ARCHIVED", "Archived assignments cannot be modified")

    fields = payload.model_fields_set
    if "title" in fields:
        if payload.title is None:
            raise ApiError(422, "INVALID_TITLE", "Assignment title cannot be null")
        assignment.title = payload.title
    if "description" in fields:
        assignment.description = payload.description
    if "due_at" in fields:
        assignment.due_at = normalize_optional_utc_naive(payload.due_at)
    if "hard_deadline" in fields and payload.hard_deadline is not None:
        assignment.hard_deadline = bool(payload.hard_deadline)

    assignment.updated_at = _effective_now(now_utc)
    db.commit()
    loaded = _load_assignment_with_relations(db, assignment.id)
    assert loaded is not None
    return _build_teach_assignment_detail(db, scoped, loaded, teacher_class_ids=teacher_class_ids)


def replace_assignment_problems(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
    problem_ids: Sequence[int],
    now_utc: dt.datetime | None = None,
) -> TeachAssignmentDetailResponse:
    assignment, teacher_class_ids = _get_authorized_teach_assignment(
        db,
        scoped,
        assignment_id,
        require_write=True,
        for_update=True,
    )
    if assignment.status == AssignmentStatus.ARCHIVED.value:
        raise ApiError(409, "ASSIGNMENT_ARCHIVED", "Archived assignments cannot be modified")
    if assignment.status == AssignmentStatus.PUBLISHED.value and not problem_ids:
        raise ApiError(
            422,
            "ASSIGNMENT_NO_PROBLEMS",
            "Published assignment must contain at least one published problem",
        )

    now = _effective_now(now_utc)
    _validate_and_replace_problems(
        db,
        scoped=scoped,
        assignment=assignment,
        problem_ids=problem_ids,
        now=now,
    )
    assignment.updated_at = now
    db.commit()
    loaded = _load_assignment_with_relations(db, assignment.id)
    assert loaded is not None
    return _build_teach_assignment_detail(db, scoped, loaded, teacher_class_ids=teacher_class_ids)


def replace_assignment_targets(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
    class_ids: Sequence[int],
    student_ids: Sequence[int],
    now_utc: dt.datetime | None = None,
) -> TeachAssignmentDetailResponse:
    assignment, teacher_class_ids = _get_authorized_teach_assignment(
        db,
        scoped,
        assignment_id,
        require_write=True,
        for_update=True,
    )
    if assignment.status == AssignmentStatus.ARCHIVED.value:
        raise ApiError(409, "ASSIGNMENT_ARCHIVED", "Archived assignments cannot be modified")
    if assignment.status == AssignmentStatus.PUBLISHED.value and not class_ids:
        raise ApiError(
            422,
            "ASSIGNMENT_NO_CLASS_TARGETS",
            "Published assignment must target at least one class",
        )

    now = _effective_now(now_utc)
    _validate_and_replace_targets(
        db,
        scoped=scoped,
        assignment=assignment,
        class_ids=class_ids,
        student_ids=student_ids,
        now=now,
    )
    assignment.updated_at = now
    db.commit()
    loaded = _load_assignment_with_relations(db, assignment.id)
    assert loaded is not None
    return _build_teach_assignment_detail(db, scoped, loaded, teacher_class_ids=teacher_class_ids)


def publish_assignment(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
    now_utc: dt.datetime | None = None,
) -> TeachAssignmentDetailResponse:
    assignment, teacher_class_ids = _get_authorized_teach_assignment(
        db,
        scoped,
        assignment_id,
        require_write=True,
        for_update=True,
    )
    if assignment.status == AssignmentStatus.ARCHIVED.value:
        raise ApiError(409, "ASSIGNMENT_ARCHIVED", "Archived assignments cannot be published")

    if assignment.status == AssignmentStatus.PUBLISHED.value:
        return _build_teach_assignment_detail(
            db,
            scoped,
            assignment,
            teacher_class_ids=teacher_class_ids,
        )

    locked_problem_ids = (
        db.execute(
            select(AssignmentProblem.problem_id)
            .where(AssignmentProblem.assignment_id == assignment.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )
    if not locked_problem_ids:
        raise ApiError(
            422,
            "ASSIGNMENT_NO_PROBLEMS",
            "Assignment must contain at least one published problem before publishing",
        )

    locked_problems = (
        db.execute(
            select(Problem)
            .where(Problem.id.in_(locked_problem_ids))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    unpublished_ids: list[int] = []
    invisible_ids: list[int] = []
    for prob in locked_problems:
        if prob.status != "published":
            unpublished_ids.append(prob.id)
        elif not _is_problem_student_visible_in_org(prob, scoped.org_id):
            invisible_ids.append(prob.id)

    if unpublished_ids:
        raise ApiError(
            422,
            "PROBLEM_NOT_PUBLISHED",
            "All problems in a published assignment must be published",
            extra={"invalid_problem_ids": unpublished_ids},
        )
    if invisible_ids:
        raise ApiError(
            422,
            "PROBLEM_NOT_VISIBLE",
            "All problems in a published assignment must be visible to students in this organization",
            extra={"invalid_problem_ids": invisible_ids},
        )

    has_class_target = (
        db.execute(
            select(AssignmentTarget.id)
            .where(
                AssignmentTarget.assignment_id == assignment.id,
                AssignmentTarget.target_type == AssignmentTargetType.CLASS.value,
                AssignmentTarget.class_id.is_not(None),
            )
            .limit(1)
            .with_for_update()
        ).scalar_one_or_none()
        is not None
    )
    if not has_class_target:
        raise ApiError(
            422,
            "ASSIGNMENT_NO_CLASS_TARGETS",
            "Assignment must target at least one class before publishing",
        )

    now = _effective_now(now_utc)
    assignment.status = AssignmentStatus.PUBLISHED.value
    assignment.published_at = now
    assignment.updated_at = now
    db.commit()
    loaded = _load_assignment_with_relations(db, assignment.id)
    assert loaded is not None
    return _build_teach_assignment_detail(db, scoped, loaded, teacher_class_ids=teacher_class_ids)


def archive_assignment(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
    now_utc: dt.datetime | None = None,
) -> TeachAssignmentDetailResponse:
    assignment, teacher_class_ids = _get_authorized_teach_assignment(
        db,
        scoped,
        assignment_id,
        require_write=True,
        for_update=True,
    )
    if assignment.status != AssignmentStatus.ARCHIVED.value:
        now = _effective_now(now_utc)
        assignment.status = AssignmentStatus.ARCHIVED.value
        assignment.updated_at = now
        db.commit()
    loaded = _load_assignment_with_relations(db, assignment.id)
    assert loaded is not None
    return _build_teach_assignment_detail(db, scoped, loaded, teacher_class_ids=teacher_class_ids)


def _fetch_user_problem_status_map(
    db: Session,
    *,
    user_ids: Sequence[int],
    problem_ids: Sequence[int],
) -> dict[tuple[int, int], UserProblemStatus]:
    if not user_ids or not problem_ids:
        return {}
    rows = (
        db.execute(
            select(UserProblemStatus).where(
                UserProblemStatus.user_id.in_(user_ids),
                UserProblemStatus.problem_id.in_(problem_ids),
            )
        )
        .scalars()
        .all()
    )
    return {(int(row.user_id), int(row.problem_id)): row for row in rows}


def get_assignment_matrix(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
    class_id: int | None = None,
) -> AssignmentMatrixResponse:
    assignment, teacher_class_ids = _get_authorized_teach_assignment(
        db,
        scoped,
        assignment_id,
        require_write=False,
    )
    if class_id is not None:
        get_authorized_teach_class(db, scoped, class_id)

    restrict_class_ids, include_direct = _compute_teacher_matrix_scope(
        scoped,
        assignment,
        teacher_class_ids,
    )
    targets_resp = _assignment_targets_to_response(
        assignment,
        restrict_class_ids=restrict_class_ids,
        include_direct_students=include_direct,
    )
    problems_resp = _assignment_problems_to_response(assignment)
    resolved_students = _resolve_target_students(
        db,
        org_id=assignment.org_id,
        targets=assignment.targets,
        restrict_class_ids=restrict_class_ids,
        include_direct_students=include_direct,
        filter_class_id=class_id,
    )

    student_ids = [entry.user.id for entry in resolved_students]
    problem_ids = [prob.problem_id for prob in problems_resp]
    status_map = _fetch_user_problem_status_map(
        db,
        user_ids=student_ids,
        problem_ids=problem_ids,
    )

    per_problem_on_time: dict[int, int] = {pid: 0 for pid in problem_ids}
    per_problem_late: dict[int, int] = {pid: 0 for pid in problem_ids}

    matrix_rows: list[AssignmentMatrixStudentRowResponse] = []
    for entry in resolved_students:
        cells: list[AssignmentMatrixCellResponse] = []
        cell_statuses: list[AssignmentCellStatus] = []
        for prob in problems_resp:
            status_row = status_map.get((entry.user.id, prob.problem_id))
            cell_status = derive_assignment_cell_status(
                status_row,
                published_at=assignment.published_at,
                due_at=assignment.due_at,
                hard_deadline=bool(assignment.hard_deadline),
            )
            cell_statuses.append(cell_status)
            if cell_status in (
                AssignmentCellStatus.PRE_ASSIGNED_AC,
                AssignmentCellStatus.ON_TIME_AC,
            ):
                per_problem_on_time[prob.problem_id] += 1
            elif cell_status == AssignmentCellStatus.LATE_AC:
                per_problem_late[prob.problem_id] += 1
            cells.append(
                AssignmentMatrixCellResponse(
                    problem_id=prob.problem_id,
                    problem_code=prob.problem_code,
                    status=cell_status,
                    first_ac_at=status_row.first_ac_at if status_row is not None else None,
                    attempt_count=int(status_row.attempt_count) if status_row is not None else 0,
                )
            )
        progress = compute_assignment_progress(cell_statuses)
        matrix_rows.append(
            AssignmentMatrixStudentRowResponse(
                student_id=entry.user.id,
                username=entry.user.username,
                display_name=entry.user.display_name,
                class_ids=list(entry.class_ids),
                class_names=list(entry.class_names),
                cells=cells,
                pre_assigned_count=progress.pre_assigned_count,
                on_time_count=progress.on_time_count,
                completed_on_time=progress.completed_on_time,
                completed_late=progress.completed_late,
                completed_total=progress.completed_total,
                total_problems=progress.total_problems,
                completion_rate=progress.completion_rate,
            )
        )

    total_students = len(matrix_rows)
    total_problems = len(problems_resp)
    avg_rate = (
        round(sum(row.completion_rate for row in matrix_rows) / total_students, 4)
        if total_students > 0
        else 0.0
    )
    per_problem_summaries = [
        AssignmentMatrixProblemSummaryResponse(
            problem_id=prob.problem_id,
            problem_code=prob.problem_code,
            title=prob.title,
            completed_on_time=per_problem_on_time[prob.problem_id],
            completed_late=per_problem_late[prob.problem_id],
            completed_total=per_problem_on_time[prob.problem_id] + per_problem_late[prob.problem_id],
            completion_rate=(
                round(
                    (per_problem_on_time[prob.problem_id] + per_problem_late[prob.problem_id])
                    / total_students,
                    4,
                )
                if total_students > 0
                else 0.0
            ),
        )
        for prob in problems_resp
    ]

    return AssignmentMatrixResponse(
        assignment=AssignmentMatrixHeaderResponse(
            id=assignment.id,
            org_id=assignment.org_id,
            title=assignment.title,
            description=assignment.description,
            status=AssignmentStatus(assignment.status),
            published_at=assignment.published_at,
            due_at=assignment.due_at,
            hard_deadline=bool(assignment.hard_deadline),
        ),
        filter_class_id=class_id,
        available_classes=targets_resp.classes,
        problems=problems_resp,
        rows=matrix_rows,
        summary=AssignmentMatrixSummaryResponse(
            total_students=total_students,
            total_problems=total_problems,
            average_completion_rate=avg_rate,
            per_problem=per_problem_summaries,
        ),
    )


def build_assignment_matrix_csv_stream(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
    class_id: int | None = None,
) -> tuple[int, Iterator[str]]:
    matrix = get_assignment_matrix(
        db,
        scoped=scoped,
        assignment_id=assignment_id,
        class_id=class_id,
    )
    problem_cols = [
        CsvAssignmentProblemColumn(
            problem_id=prob.problem_id,
            problem_code=prob.problem_code,
            title=prob.title,
        )
        for prob in matrix.problems
    ]
    csv_rows = [
        CsvAssignmentStudentRow(
            username=row.username,
            display_name=row.display_name,
            class_names=tuple(row.class_names),
            cells_by_problem={
                cell.problem_id: CsvAssignmentCellData(
                    status=cell.status,
                    first_ac_at=cell.first_ac_at,
                )
                for cell in row.cells
            },
            completed_on_time=row.completed_on_time,
            completed_late=row.completed_late,
            completion_rate=row.completion_rate,
        )
        for row in matrix.rows
    ]
    return matrix.assignment.id, iter_assignment_matrix_csv(problem_cols, csv_rows)


def get_assignment_cell_submissions(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    assignment_id: int,
    student_id: int,
    problem_id: int,
    now_utc: dt.datetime | None = None,
) -> AssignmentCellSubmissionsResponse:
    assignment, teacher_class_ids = _get_authorized_teach_assignment(
        db,
        scoped,
        assignment_id,
        require_write=False,
    )

    problem_link = next(
        (link for link in assignment.problem_links if link.problem_id == problem_id),
        None,
    )
    if problem_link is None:
        raise ApiError(404, "NOT_FOUND", "Problem is not part of this assignment")

    restrict_class_ids, include_direct = _compute_teacher_matrix_scope(
        scoped,
        assignment,
        teacher_class_ids,
    )
    resolved_students = _resolve_target_students(
        db,
        org_id=assignment.org_id,
        targets=assignment.targets,
        restrict_class_ids=restrict_class_ids,
        include_direct_students=include_direct,
    )
    student_entry = next((entry for entry in resolved_students if entry.user.id == student_id), None)
    if student_entry is None:
        raise ApiError(404, "NOT_FOUND", "Student is not targeted by this assignment")

    problem = problem_link.problem
    now = _effective_now(now_utc)
    hidden_contest_ids = governance_seams.get_hidden_active_contest_ids(
        db,
        scoped.org_id,
        now=now,
    )
    problem_in_active_contest = governance_seams.is_problem_in_active_contest(
        db,
        problem.id,
        now_utc=now,
    )

    submissions = (
        db.execute(
            select(Submission)
            .options(
                selectinload(Submission.detail),
                selectinload(Submission.user),
                selectinload(Submission.problem),
            )
            .where(
                Submission.org_id == scoped.org_id,
                Submission.user_id == student_id,
                Submission.problem_id == problem.id,
            )
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .limit(100)
        )
        .scalars()
        .all()
    )

    visible_details = []
    for sub in submissions:
        if sub.context_type == "contest":
            if problem_in_active_contest:
                continue
            if sub.context_id is not None and int(sub.context_id) in hidden_contest_ids:
                continue
        if not can_view_submission(scoped.auth, sub, problem):
            continue
        if sub.detail is None:
            continue
        visible_details.append(
            submission_to_detail(
                sub,
                sub.detail,
                problem_code=problem.problem_code,
                username=student_entry.user.username,
                display_name=student_entry.user.display_name,
            )
        )

    status_row = db.get(UserProblemStatus, (student_id, problem.id))
    cell_status = derive_assignment_cell_status(
        status_row,
        published_at=assignment.published_at,
        due_at=assignment.due_at,
        hard_deadline=bool(assignment.hard_deadline),
    )

    return AssignmentCellSubmissionsResponse(
        assignment_id=assignment.id,
        student_id=student_entry.user.id,
        username=student_entry.user.username,
        display_name=student_entry.user.display_name,
        problem_id=problem.id,
        problem_code=problem.problem_code,
        problem_title=_problem_primary_title(problem),
        cell_status=cell_status,
        first_ac_at=status_row.first_ac_at if status_row is not None else None,
        attempt_count=int(status_row.attempt_count) if status_row is not None else 0,
        items=visible_details,
    )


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


def list_student_assignments(
    db: Session,
    *,
    ctx: AuthContext,
    now_utc: dt.datetime | None = None,
) -> StudentAssignmentListResponse:
    if ctx.actor_user.role != Role.STUDENT or ctx.actor_user.org_id is None:
        return StudentAssignmentListResponse(items=[])

    org_id = ctx.actor_user.org_id
    student_id = ctx.actor_user.id
    enrolled_class_ids = _student_enrolled_class_ids(db, org_id=org_id, student_id=student_id)

    assignments = (
        db.execute(
            select(Assignment)
            .options(
                selectinload(Assignment.problem_links).selectinload(AssignmentProblem.problem)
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
        .scalars()
        .all()
    )
    if not assignments:
        return StudentAssignmentListResponse(items=[])

    all_problem_ids = sorted(
        {link.problem_id for asgn in assignments for link in asgn.problem_links}
    )
    status_map = _fetch_user_problem_status_map(
        db,
        user_ids=[student_id],
        problem_ids=all_problem_ids,
    )
    now = _effective_now(now_utc)

    items: list[StudentAssignmentSummaryResponse] = []
    for asgn in assignments:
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
            StudentAssignmentSummaryResponse(
                id=asgn.id,
                title=asgn.title,
                description=asgn.description,
                status=AssignmentStatus(asgn.status),
                published_at=asgn.published_at,
                due_at=asgn.due_at,
                hard_deadline=bool(asgn.hard_deadline),
                is_overdue=is_overdue,
                progress=StudentAssignmentProgressResponse(
                    total_problems=progress.total_problems,
                    pre_assigned_count=progress.pre_assigned_count,
                    on_time_count=progress.on_time_count,
                    completed_on_time=progress.completed_on_time,
                    completed_late=progress.completed_late,
                    completed_total=progress.completed_total,
                    completion_rate=progress.completion_rate,
                ),
            )
        )
    return StudentAssignmentListResponse(items=items)


def get_student_assignment_detail(
    db: Session,
    *,
    ctx: AuthContext,
    assignment_id: int,
    now_utc: dt.datetime | None = None,
) -> StudentAssignmentDetailResponse:
    if ctx.actor_user.role != Role.STUDENT or ctx.actor_user.org_id is None:
        raise ApiError(404, "NOT_FOUND", "Assignment not found")

    org_id = ctx.actor_user.org_id
    student_id = ctx.actor_user.id
    enrolled_class_ids = _student_enrolled_class_ids(db, org_id=org_id, student_id=student_id)

    assignment = db.execute(
        select(Assignment)
        .options(
            selectinload(Assignment.problem_links)
            .selectinload(AssignmentProblem.problem)
            .selectinload(Problem.statements),
        )
        .where(
            Assignment.id == assignment_id,
            Assignment.org_id == org_id,
            Assignment.status == AssignmentStatus.PUBLISHED.value,
            _student_target_match_clause(student_id, enrolled_class_ids),
        )
    ).scalar_one_or_none()
    if assignment is None:
        raise ApiError(404, "NOT_FOUND", "Assignment not found")

    ordered_links = [
        link
        for link in sorted(
            assignment.problem_links,
            key=lambda link: (link.sort_order, link.problem_id),
        )
        if link.problem.status == "published"
        and _is_problem_student_visible_in_org(link.problem, org_id)
    ]
    problem_ids = [link.problem_id for link in ordered_links]
    status_map = _fetch_user_problem_status_map(
        db,
        user_ids=[student_id],
        problem_ids=problem_ids,
    )

    problem_items: list[StudentAssignmentProblemResponse] = []
    cell_statuses: list[AssignmentCellStatus] = []
    for link in ordered_links:
        status_row = status_map.get((student_id, link.problem_id))
        cell_status = derive_assignment_cell_status(
            status_row,
            published_at=assignment.published_at,
            due_at=assignment.due_at,
            hard_deadline=bool(assignment.hard_deadline),
        )
        cell_statuses.append(cell_status)
        problem_items.append(
            StudentAssignmentProblemResponse(
                problem_id=link.problem_id,
                problem_code=link.problem.problem_code,
                title=_problem_primary_title(link.problem),
                difficulty=cast(ProblemDifficulty, link.problem.difficulty),
                sort_order=link.sort_order,
                cell_status=cell_status,
                first_ac_at=status_row.first_ac_at if status_row is not None else None,
                attempt_count=int(status_row.attempt_count) if status_row is not None else 0,
            )
        )

    progress = compute_assignment_progress(cell_statuses)
    now = _effective_now(now_utc)
    is_overdue = assignment.due_at is not None and now > normalize_utc_naive(assignment.due_at)

    return StudentAssignmentDetailResponse(
        id=assignment.id,
        title=assignment.title,
        description=assignment.description,
        status=AssignmentStatus(assignment.status),
        published_at=assignment.published_at,
        due_at=assignment.due_at,
        hard_deadline=bool(assignment.hard_deadline),
        is_overdue=is_overdue,
        progress=StudentAssignmentProgressResponse(
            total_problems=progress.total_problems,
            pre_assigned_count=progress.pre_assigned_count,
            on_time_count=progress.on_time_count,
            completed_on_time=progress.completed_on_time,
            completed_late=progress.completed_late,
            completed_total=progress.completed_total,
            completion_rate=progress.completion_rate,
        ),
        problems=problem_items,
    )
