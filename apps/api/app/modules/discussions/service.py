from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any, Literal, cast

from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.orm import Session, selectinload

from app.core.clock import normalize_utc_naive
from app.models.classroom import Classroom
from app.models.community import DiscussionReply, DiscussionThread
from app.models.org_user import Organization, User
from app.models.problem import MediaAsset, Problem
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.contests.service import (
    PROBLEM_DISCUSSION_LOCKED_CODE,
    PROBLEM_DISCUSSION_LOCKED_MESSAGE,
    can_view_problem_via_started_contest,
    get_active_exam_lock_status,
    get_locked_discussion_problem_ids_for_org,
    is_problem_discussion_locked_for_org,
    student_contest_problem_ids,
)
from app.modules.discussions.domain import (
    DELETED_REPLY_TOMBSTONE,
    DiscussionValidationError,
    can_accept_reply,
    can_delete_reply,
    can_delete_thread,
    can_edit_reply,
    can_edit_thread,
    can_use_category,
    is_admin_role,
    is_teacher_or_above,
    normalize_optional_reason,
    normalize_reply_content,
    normalize_thread_content,
    normalize_thread_title,
    validate_category,
    validate_scope_filter,
    validate_scope_target_consistency,
    validate_scope_type,
    validate_sort,
)
from app.modules.discussions.schemas import (
    CreateDiscussionReplyRequest,
    CreateDiscussionThreadRequest,
    DiscussionAuthorSummary,
    DiscussionClassSummary,
    DiscussionProblemSummary,
    DiscussionReplyChildItem,
    DiscussionReplyItem,
    DiscussionReplyListResponse,
    DiscussionThreadDetailResponse,
    DiscussionThreadListResponse,
    DiscussionThreadSummary,
    DiscussionUpvoteResponse,
    ProblemDiscussionStatusResponse,
    UpdateDiscussionReplyRequest,
    UpdateDiscussionThreadRequest,
)
from app.modules.moderation.service import (
    get_user_upvoted_target_ids,
    record_moderation_log,
    toggle_content_upvote,
)
from app.modules.moderation.ugc_markdown import (
    DEFAULT_MAX_UGC_IMAGES,
    UgcMarkdownError,
    validate_ugc_markdown,
)
from app.modules.orgs.quotas import assert_org_active_for_execution, is_mysql_session
from app.modules.problems.assets_service import (
    attach_assets_to_target,
    register_asset_target_authorizer,
)
from app.modules.problems.markdown_validation import (
    build_ngram_boolean_query,
    escape_like_pattern,
)
from app.modules.problems.service import (
    _choose_primary_statement,
    can_view_problem,
    find_problem_by_id_or_code,
)

DiscussionScopeLiteral = Literal["problem", "org_forum"]
DiscussionCategoryLiteral = Literal["qa", "solution", "share", "announcement"]


def _can_actor_view_problem_for_discussion(
    db: Session,
    ctx: AuthContext,
    problem: Problem,
    *,
    now_utc: dt.datetime,
) -> bool:
    if can_view_problem(ctx, problem):
        return True
    return can_view_problem_via_started_contest(db, ctx, problem.id, now_utc=now_utc)


def _authorize_discussion_thread_asset(
    db: Session,
    ctx: AuthContext,
    asset: MediaAsset,
    now_utc: dt.datetime,
) -> bool:
    if asset.attached_target_id is None or asset.org_id is None:
        return False
    thread = db.get(DiscussionThread, asset.attached_target_id)
    if thread is None or thread.org_id != asset.org_id:
        return False
    if thread.deleted_at is not None and not is_admin_role(ctx.actor_user.role):
        return False
    if thread.scope_type == "problem":
        if thread.problem_id is None:
            return False
        problem = db.get(Problem, thread.problem_id)
        if problem is None or not _can_actor_view_problem_for_discussion(
            db, ctx, problem, now_utc=now_utc
        ):
            return False
        if ctx.actor_user.role == Role.STUDENT and is_problem_discussion_locked_for_org(
            db, thread.org_id, problem.id, now_utc=now_utc
        ):
            raise ApiError(403, PROBLEM_DISCUSSION_LOCKED_CODE, PROBLEM_DISCUSSION_LOCKED_MESSAGE)
    return True


def _authorize_discussion_reply_asset(
    db: Session,
    ctx: AuthContext,
    asset: MediaAsset,
    now_utc: dt.datetime,
) -> bool:
    if asset.attached_target_id is None or asset.org_id is None:
        return False
    reply = db.get(DiscussionReply, asset.attached_target_id)
    if reply is None or reply.org_id != asset.org_id:
        return False
    if reply.deleted_at is not None and not is_admin_role(ctx.actor_user.role):
        return False
    thread = db.get(DiscussionThread, reply.thread_id)
    if thread is None or thread.org_id != asset.org_id:
        return False
    if thread.deleted_at is not None and not is_admin_role(ctx.actor_user.role):
        return False
    if thread.scope_type == "problem":
        if thread.problem_id is None:
            return False
        problem = db.get(Problem, thread.problem_id)
        if problem is None or not _can_actor_view_problem_for_discussion(
            db, ctx, problem, now_utc=now_utc
        ):
            return False
        if ctx.actor_user.role == Role.STUDENT and is_problem_discussion_locked_for_org(
            db, thread.org_id, problem.id, now_utc=now_utc
        ):
            raise ApiError(403, PROBLEM_DISCUSSION_LOCKED_CODE, PROBLEM_DISCUSSION_LOCKED_MESSAGE)
    return True


def register_discussion_asset_authorizers() -> None:
    register_asset_target_authorizer("discussion_thread", _authorize_discussion_thread_asset)
    register_asset_target_authorizer("discussion_reply", _authorize_discussion_reply_asset)


def enforce_not_in_exam_mode(
    db: Session,
    ctx: AuthContext,
    *,
    now_utc: dt.datetime,
) -> None:
    if ctx.actor_user.role != Role.STUDENT:
        return
    lock_status = get_active_exam_lock_status(db, ctx=ctx, now_utc=now_utc)
    if lock_status.in_active_exam:
        raise ApiError(
            403,
            "EXAM_MODE_ACTIVE",
            "Discussions are disabled during an active Exam Mode contest",
            extra={"contest_id": lock_status.contest_id},
        )


def _to_author_summary(user: User | None, fallback_id: int) -> DiscussionAuthorSummary:
    if user is None:
        return DiscussionAuthorSummary(
            id=fallback_id,
            username=f"user_{fallback_id}",
            display_name=f"User #{fallback_id}",
            role="student",
            status="disabled",
        )
    return DiscussionAuthorSummary(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        status=user.status,
    )


def _load_users_map(db: Session, user_ids: set[int]) -> dict[int, User]:
    if not user_ids:
        return {}
    rows = db.execute(select(User).where(User.id.in_(user_ids))).scalars().all()
    return {row.id: row for row in rows}


def _load_problems_map(db: Session, problem_ids: set[int]) -> dict[int, DiscussionProblemSummary]:
    if not problem_ids:
        return {}
    rows = (
        db.execute(
            select(Problem)
            .options(selectinload(Problem.statements))
            .where(Problem.id.in_(problem_ids))
        )
        .scalars()
        .all()
    )
    out: dict[int, DiscussionProblemSummary] = {}
    for prob in rows:
        primary = _choose_primary_statement(prob.statements)
        out[prob.id] = DiscussionProblemSummary(
            id=prob.id,
            problem_code=prob.problem_code,
            title=primary.title if primary is not None else prob.problem_code,
        )
    return out


def _load_classes_map(db: Session, class_ids: set[int]) -> dict[int, DiscussionClassSummary]:
    if not class_ids:
        return {}
    rows = db.execute(select(Classroom).where(Classroom.id.in_(class_ids))).scalars().all()
    return {
        row.id: DiscussionClassSummary(id=row.id, name=row.name, status=row.status)
        for row in rows
    }


def _content_excerpt(content: str, max_len: int = 220) -> str:
    flat = " ".join(content.split())
    return flat if len(flat) <= max_len else f"{flat[: max_len - 1]}…"


def _next_updated_at(previous: dt.datetime | None, now: dt.datetime) -> dt.datetime:
    normalized_now = normalize_utc_naive(now)
    if previous is None:
        return normalized_now
    normalized_prev = normalize_utc_naive(previous)
    if normalized_now <= normalized_prev:
        return normalized_prev + dt.timedelta(milliseconds=1)
    return normalized_now


def _validate_ugc_or_422(content: str) -> tuple[str, ...]:
    try:
        res = validate_ugc_markdown(content, max_images=DEFAULT_MAX_UGC_IMAGES)
    except UgcMarkdownError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc
    return res.asset_public_ids


def _build_discussion_search_clause(db: Session, raw_q: str) -> Any:
    trimmed = raw_q.strip()
    ft_query = build_ngram_boolean_query(trimmed)
    if is_mysql_session(db) and ft_query is not None:
        return text(
            "MATCH(discussion_threads.title, discussion_threads.content) "
            "AGAINST (:disc_ft_query IN BOOLEAN MODE)"
        ).bindparams(disc_ft_query=ft_query)
    pattern = f"%{escape_like_pattern(trimmed)}%"
    return or_(
        DiscussionThread.title.ilike(pattern, escape="\\"),
        DiscussionThread.content.ilike(pattern, escape="\\"),
    )


def _resolve_visible_problem_for_discussion(
    db: Session,
    scoped: OrgScopedAuthContext,
    *,
    problem_id: int | None,
    problem_code: str | None,
    now_utc: dt.datetime,
) -> Problem:
    problem: Problem | None = None
    if problem_id is not None:
        problem = find_problem_by_id_or_code(db, str(problem_id))
        if problem is not None and problem_code is not None and problem_code.strip():
            if problem.problem_code.upper() != problem_code.strip().upper():
                raise ApiError(
                    422,
                    "INVALID_SCOPE",
                    "problem_id and problem_code refer to different problems",
                )
    elif problem_code is not None and problem_code.strip():
        problem = find_problem_by_id_or_code(db, problem_code)

    if problem is None or not _can_actor_view_problem_for_discussion(
        db, scoped.auth, problem, now_utc=now_utc
    ):
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")
    return problem


def _validate_same_org_active_class(
    db: Session,
    *,
    org_id: int,
    class_id: int,
) -> Classroom:
    classroom = db.get(Classroom, class_id)
    if classroom is None or classroom.org_id != org_id:
        raise ApiError(404, "CLASS_NOT_FOUND", "Class not found")
    if classroom.status != "active":
        raise ApiError(
            422,
            "CLASS_ARCHIVED",
            "Cannot scope a discussion thread to an archived class",
        )
    return classroom


def _enforce_problem_not_contest_locked_for_student(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    problem_id: int | None,
    now_utc: dt.datetime,
) -> bool:
    if problem_id is None:
        return False
    locked = is_problem_discussion_locked_for_org(db, scoped.org_id, problem_id, now_utc=now_utc)
    if locked and scoped.actor_user.role == Role.STUDENT:
        raise ApiError(403, PROBLEM_DISCUSSION_LOCKED_CODE, PROBLEM_DISCUSSION_LOCKED_MESSAGE)
    return locked


def _load_thread_for_read(
    db: Session,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    *,
    now_utc: dt.datetime,
    for_update: bool = False,
    allow_deleted_for_admin: bool = True,
) -> tuple[DiscussionThread, bool]:
    stmt = select(DiscussionThread).where(DiscussionThread.id == thread_id)
    if for_update:
        stmt = stmt.execution_options(populate_existing=True)
        if is_mysql_session(db):
            stmt = stmt.with_for_update()
    thread = db.execute(stmt).scalar_one_or_none()
    if thread is None or thread.org_id != scoped.org_id:
        raise ApiError(404, "DISCUSSION_NOT_FOUND", "Discussion thread not found")
    if thread.deleted_at is not None and not (
        allow_deleted_for_admin and is_admin_role(scoped.actor_user.role)
    ):
        raise ApiError(404, "DISCUSSION_NOT_FOUND", "Discussion thread not found")

    locked_by_contest = False
    if thread.scope_type == "problem":
        if thread.problem_id is None:
            raise ApiError(404, "DISCUSSION_NOT_FOUND", "Discussion thread not found")
        problem = db.get(Problem, thread.problem_id)
        if problem is None or not _can_actor_view_problem_for_discussion(
            db, scoped.auth, problem, now_utc=now_utc
        ):
            raise ApiError(404, "DISCUSSION_NOT_FOUND", "Discussion thread not found")
        locked_by_contest = _enforce_problem_not_contest_locked_for_student(
            db,
            scoped=scoped,
            problem_id=problem.id,
            now_utc=now_utc,
        )
    return thread, locked_by_contest


def _build_thread_detail(
    db: Session,
    scoped: OrgScopedAuthContext,
    thread: DiscussionThread,
    *,
    locked_by_contest: bool,
) -> DiscussionThreadDetailResponse:
    users_map = _load_users_map(db, {thread.author_id})
    problems_map = (
        _load_problems_map(db, {thread.problem_id}) if thread.problem_id is not None else {}
    )
    classes_map = (
        _load_classes_map(db, {thread.class_id}) if thread.class_id is not None else {}
    )
    upvoted_ids = get_user_upvoted_target_ids(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="discussion_thread",
        target_ids=[thread.id],
    )

    actor_id = scoped.actor_user.id
    actor_role = scoped.actor_user.role
    is_deleted = thread.deleted_at is not None
    is_locked = bool(thread.is_locked)
    teacher_plus = is_teacher_or_above(actor_role)

    return DiscussionThreadDetailResponse(
        id=thread.id,
        org_id=thread.org_id,
        scope_type=cast(DiscussionScopeLiteral, thread.scope_type),
        problem_id=thread.problem_id,
        problem=problems_map.get(thread.problem_id) if thread.problem_id is not None else None,
        class_id=thread.class_id,
        classroom=classes_map.get(thread.class_id) if thread.class_id is not None else None,
        category=cast(DiscussionCategoryLiteral, thread.category),
        title=thread.title,
        content=thread.content,
        is_pinned=bool(thread.is_pinned),
        is_locked=is_locked,
        accepted_reply_id=thread.accepted_reply_id,
        reply_count=int(thread.reply_count),
        upvote_count=int(thread.upvote_count),
        my_upvoted=thread.id in upvoted_ids,
        locked_by_active_contest=locked_by_contest,
        lock_message=PROBLEM_DISCUSSION_LOCKED_MESSAGE if locked_by_contest else None,
        author=_to_author_summary(users_map.get(thread.author_id), thread.author_id),
        last_activity_at=thread.last_activity_at,
        deleted_at=thread.deleted_at,
        deleted_by=thread.deleted_by,
        created_at=thread.created_at,
        updated_at=thread.updated_at,
        can_edit=(
            not is_deleted
            and (not is_locked or teacher_plus)
            and can_edit_thread(
                actor_user_id=actor_id,
                actor_role=actor_role,
                author_id=thread.author_id,
            )
        ),
        can_delete=(
            not is_deleted
            and can_delete_thread(
                actor_user_id=actor_id,
                actor_role=actor_role,
                author_id=thread.author_id,
            )
        ),
        can_reply=not is_deleted and not is_locked,
        can_pin=not is_deleted and teacher_plus,
        can_lock=not is_deleted and teacher_plus,
        can_accept_reply=(
            not is_deleted
            and thread.category == "qa"
            and can_accept_reply(
                actor_user_id=actor_id,
                actor_role=actor_role,
                thread_author_id=thread.author_id,
            )
        ),
        can_restore=is_deleted and is_admin_role(actor_role),
    )


def get_problem_discussion_status(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    problem_code: str,
    now_utc: dt.datetime,
) -> ProblemDiscussionStatusResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    problem = _resolve_visible_problem_for_discussion(
        db,
        scoped,
        problem_id=None,
        problem_code=problem_code,
        now_utc=now_utc,
    )
    locked = is_problem_discussion_locked_for_org(db, scoped.org_id, problem.id, now_utc=now_utc)
    return ProblemDiscussionStatusResponse(
        problem_id=problem.id,
        problem_code=problem.problem_code,
        locked_by_active_contest=locked,
        message=PROBLEM_DISCUSSION_LOCKED_MESSAGE if locked else None,
    )


def list_discussion_classes(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    now_utc: dt.datetime,
) -> list[DiscussionClassSummary]:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    rows = (
        db.execute(
            select(Classroom)
            .where(Classroom.org_id == scoped.org_id, Classroom.status == "active")
            .order_by(Classroom.name.asc(), Classroom.id.asc())
        )
        .scalars()
        .all()
    )
    return [DiscussionClassSummary(id=c.id, name=c.name, status=c.status) for c in rows]


def list_discussion_threads(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    now_utc: dt.datetime,
    scope_type: str = "all",
    problem_id: int | None = None,
    problem_code: str | None = None,
    class_id: int | None = None,
    category: str | None = None,
    q: str | None = None,
    author_id: int | None = None,
    sort: str = "activity",
    homepage_highlights: bool = False,
    include_deleted: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> DiscussionThreadListResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)

    try:
        scope_filter = validate_scope_filter(scope_type)
        sort_key = validate_sort(sort)
        category_filter = validate_category(category) if category else None
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    if include_deleted and not is_admin_role(scoped.actor_user.role):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only Org Admin or Super Admin may include deleted discussions",
        )

    filters: list[Any] = [DiscussionThread.org_id == scoped.org_id]
    if not include_deleted:
        filters.append(DiscussionThread.deleted_at.is_(None))

    if scope_filter != "all":
        filters.append(DiscussionThread.scope_type == scope_filter)

    resolved_problem: Problem | None = None
    explicit_problem_locked = False
    if problem_id is not None or (problem_code is not None and problem_code.strip()):
        resolved_problem = _resolve_visible_problem_for_discussion(
            db,
            scoped,
            problem_id=problem_id,
            problem_code=problem_code,
            now_utc=now_utc,
        )
        explicit_problem_locked = _enforce_problem_not_contest_locked_for_student(
            db,
            scoped=scoped,
            problem_id=resolved_problem.id,
            now_utc=now_utc,
        )
        filters.append(DiscussionThread.scope_type == "problem")
        filters.append(DiscussionThread.problem_id == resolved_problem.id)
    else:
        if homepage_highlights or scoped.actor_user.role == Role.STUDENT:
            locked_pids = get_locked_discussion_problem_ids_for_org(
                db, scoped.org_id, now_utc=now_utc
            )
            if locked_pids:
                filters.append(
                    or_(
                        DiscussionThread.problem_id.is_(None),
                        DiscussionThread.problem_id.not_in(locked_pids),
                    )
                )
        if scoped.actor_user.role == Role.STUDENT:
            filters.append(
                or_(
                    DiscussionThread.problem_id.is_(None),
                    DiscussionThread.problem_id.in_(
                        student_contest_problem_ids(scoped.auth, now_utc=now_utc)
                    ),
                    exists(
                        select(1).where(
                            Problem.id == DiscussionThread.problem_id,
                            Problem.status == "published",
                            or_(
                                Problem.visibility == "platform_public",
                                and_(
                                    Problem.visibility == "org_only",
                                    Problem.origin_org_id == scoped.org_id,
                                ),
                            ),
                        )
                    ),
                )
            )
        elif scoped.actor_user.role == Role.TEACHER:
            filters.append(
                or_(
                    DiscussionThread.problem_id.is_(None),
                    exists(
                        select(1).where(
                            Problem.id == DiscussionThread.problem_id,
                            or_(
                                and_(
                                    Problem.visibility == "platform_public",
                                    Problem.status == "published",
                                ),
                                and_(
                                    Problem.origin_org_id == scoped.org_id,
                                    or_(
                                        Problem.visibility == "org_only",
                                        Problem.created_by == scoped.actor_user.id,
                                    ),
                                ),
                            ),
                        )
                    ),
                )
            )

    if class_id is not None:
        classroom = db.get(Classroom, class_id)
        if classroom is None or classroom.org_id != scoped.org_id:
            raise ApiError(404, "CLASS_NOT_FOUND", "Class not found")
        filters.append(DiscussionThread.class_id == class_id)

    if category_filter is not None:
        filters.append(DiscussionThread.category == category_filter)

    if author_id is not None:
        filters.append(DiscussionThread.author_id == author_id)

    if q and q.strip():
        filters.append(_build_discussion_search_clause(db, q))

    total = int(db.execute(select(func.count(DiscussionThread.id)).where(*filters)).scalar_one())

    if homepage_highlights:
        order_cols = (DiscussionThread.last_activity_at.desc(), DiscussionThread.id.desc())
    elif sort_key == "newest":
        order_cols = (
            DiscussionThread.is_pinned.desc(),
            DiscussionThread.created_at.desc(),
            DiscussionThread.id.desc(),
        )
    elif sort_key == "upvotes":
        order_cols = (
            DiscussionThread.is_pinned.desc(),
            DiscussionThread.upvote_count.desc(),
            DiscussionThread.last_activity_at.desc(),
            DiscussionThread.id.desc(),
        )
    else:
        order_cols = (
            DiscussionThread.is_pinned.desc(),
            DiscussionThread.last_activity_at.desc(),
            DiscussionThread.id.desc(),
        )

    offset = (page - 1) * page_size
    threads = (
        db.execute(
            select(DiscussionThread)
            .where(*filters)
            .order_by(*order_cols)
            .offset(offset)
            .limit(page_size)
        )
        .scalars()
        .all()
    )

    thread_ids = [t.id for t in threads]
    author_ids = {t.author_id for t in threads}
    problem_ids = {t.problem_id for t in threads if t.problem_id is not None}
    class_ids = {t.class_id for t in threads if t.class_id is not None}

    users_map = _load_users_map(db, author_ids)
    problems_map = _load_problems_map(db, problem_ids)
    classes_map = _load_classes_map(db, class_ids)
    upvoted_ids = get_user_upvoted_target_ids(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="discussion_thread",
        target_ids=thread_ids,
    )
    page_locked_problem_ids = (
        get_locked_discussion_problem_ids_for_org(
            db, scoped.org_id, list(problem_ids), now_utc=now_utc
        )
        if problem_ids and not homepage_highlights and scoped.actor_user.role != Role.STUDENT
        else set()
    )

    return DiscussionThreadListResponse(
        items=[
            DiscussionThreadSummary(
                id=t.id,
                org_id=t.org_id,
                scope_type=cast(DiscussionScopeLiteral, t.scope_type),
                problem_id=t.problem_id,
                problem=problems_map.get(t.problem_id) if t.problem_id is not None else None,
                class_id=t.class_id,
                classroom=classes_map.get(t.class_id) if t.class_id is not None else None,
                category=cast(DiscussionCategoryLiteral, t.category),
                title=t.title,
                content_excerpt=_content_excerpt(t.content),
                is_pinned=bool(t.is_pinned),
                is_locked=bool(t.is_locked),
                accepted_reply_id=t.accepted_reply_id,
                reply_count=int(t.reply_count),
                upvote_count=int(t.upvote_count),
                my_upvoted=t.id in upvoted_ids,
                locked_by_active_contest=(
                    t.problem_id is not None and t.problem_id in page_locked_problem_ids
                ),
                author=_to_author_summary(users_map.get(t.author_id), t.author_id),
                last_activity_at=t.last_activity_at,
                deleted_at=t.deleted_at,
                created_at=t.created_at,
                updated_at=t.updated_at,
            )
            for t in threads
        ],
        total=total,
        page=page,
        page_size=page_size,
        locked_by_active_contest=explicit_problem_locked,
        lock_message=PROBLEM_DISCUSSION_LOCKED_MESSAGE if explicit_problem_locked else None,
    )


def create_discussion_thread(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    payload: CreateDiscussionThreadRequest,
    now_utc: dt.datetime,
) -> DiscussionThreadDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)

    try:
        scope_type = validate_scope_type(payload.scope_type)
        category = validate_category(payload.category)
        title = normalize_thread_title(payload.title)
        content = normalize_thread_content(payload.content)
        validate_scope_target_consistency(
            scope_type=scope_type,
            problem_id=payload.problem_id,
            problem_code=payload.problem_code,
            class_id=payload.class_id,
        )
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    if not can_use_category(scoped.actor_user.role, category):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only Teachers or Admins may post announcement discussions",
        )

    asset_ids = _validate_ugc_or_422(content)
    assert_org_active_for_execution(
        db,
        scoped.org_id,
        lock_share=not bool(asset_ids),
        lock_update=bool(asset_ids),
    )

    resolved_problem_id: int | None = None
    locked_by_contest = False
    resolved_class_id: int | None = None

    if scope_type == "problem":
        problem = _resolve_visible_problem_for_discussion(
            db,
            scoped,
            problem_id=payload.problem_id,
            problem_code=payload.problem_code,
            now_utc=now_utc,
        )
        locked_by_contest = _enforce_problem_not_contest_locked_for_student(
            db,
            scoped=scoped,
            problem_id=problem.id,
            now_utc=now_utc,
        )
        resolved_problem_id = problem.id
    elif payload.class_id is not None:
        classroom = _validate_same_org_active_class(
            db,
            org_id=scoped.org_id,
            class_id=payload.class_id,
        )
        resolved_class_id = classroom.id

    now = normalize_utc_naive(now_utc)
    thread = DiscussionThread(
        org_id=scoped.org_id,
        scope_type=scope_type,
        problem_id=resolved_problem_id,
        class_id=resolved_class_id,
        category=category,
        author_id=scoped.actor_user.id,
        title=title,
        content=content,
        is_pinned=False,
        is_locked=False,
        accepted_reply_id=None,
        reply_count=0,
        upvote_count=0,
        last_activity_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(thread)
    db.flush()

    if asset_ids:
        attach_assets_to_target(
            db,
            public_ids=asset_ids,
            target_type="discussion_thread",
            target_id=thread.id,
            org_id=scoped.org_id,
            actor_user_id=scoped.actor_user.id,
            actor_role=scoped.actor_user.role,
            now_utc=now,
        )

    db.commit()
    db.refresh(thread)
    return _build_thread_detail(db, scoped, thread, locked_by_contest=locked_by_contest)


def get_discussion_thread_detail(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    now_utc: dt.datetime,
) -> DiscussionThreadDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    thread, locked_by_contest = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        allow_deleted_for_admin=True,
    )
    return _build_thread_detail(db, scoped, thread, locked_by_contest=locked_by_contest)


def _detach_obsolete_images(
    db: Session, org: Organization, target_type: str, target_id: int, retained_ids: tuple[str, ...]
) -> None:
    query = select(MediaAsset).where(
        MediaAsset.org_id == org.id,
        MediaAsset.problem_id.is_(None),
        MediaAsset.attached_target_type == target_type,
        MediaAsset.attached_target_id == target_id,
        MediaAsset.status == "attached",
        MediaAsset.public_id.not_in(retained_ids),
    ).with_for_update()
    removed = db.scalars(query).all()
    if removed:
        for asset in removed:
            asset.status = "pending"
            asset.attached_target_type = None
            asset.attached_target_id = None
            asset.attached_at = None
        org.storage_used_bytes = max(0, org.storage_used_bytes - sum(a.size_bytes for a in removed))
        db.flush()


def update_discussion_thread(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    payload: UpdateDiscussionThreadRequest,
    now_utc: dt.datetime,
) -> DiscussionThreadDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    needs_org_storage_lock = payload.content is not None
    org = assert_org_active_for_execution(
        db,
        scoped.org_id,
        lock_share=not needs_org_storage_lock,
        lock_update=needs_org_storage_lock,
    )

    thread, locked_by_contest = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if not can_edit_thread(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        author_id=thread.author_id,
    ):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only the thread author or an admin can edit this discussion",
        )
    if thread.is_locked and not is_teacher_or_above(scoped.actor_user.role):
        raise ApiError(403, "THREAD_LOCKED", "This discussion thread is locked")

    if payload.expected_updated_at is not None:
        expected_ts = normalize_utc_naive(payload.expected_updated_at)
        current_ts = normalize_utc_naive(thread.updated_at)
        if expected_ts != current_ts:
            raise ApiError(
                409,
                "DISCUSSION_CONFLICT",
                "Discussion thread was modified by another user or moderator; reload before saving",
                extra={"current_updated_at": current_ts.isoformat()},
            )

    try:
        next_title = (
            normalize_thread_title(payload.title) if payload.title is not None else thread.title
        )
        next_content = (
            normalize_thread_content(payload.content)
            if payload.content is not None
            else thread.content
        )
        next_category = (
            validate_category(payload.category)
            if payload.category is not None
            else thread.category
        )
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    if next_category != thread.category and not can_use_category(
        scoped.actor_user.role, next_category
    ):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only Teachers or Admins may set discussion category to announcement",
        )

    next_class_id = thread.class_id
    if payload.clear_class or payload.class_id is not None:
        if thread.scope_type != "org_forum":
            raise ApiError(
                422,
                "INVALID_SCOPE",
                "Problem discussions cannot be scoped to a class",
            )
        if payload.clear_class:
            next_class_id = None
        elif payload.class_id is not None:
            classroom = _validate_same_org_active_class(
                db,
                org_id=scoped.org_id,
                class_id=payload.class_id,
            )
            next_class_id = classroom.id

    asset_ids = _validate_ugc_or_422(next_content) if payload.content is not None else ()

    now = _next_updated_at(thread.updated_at, now_utc)
    thread.title = next_title
    thread.content = next_content
    thread.category = next_category
    if next_category != "qa":
        thread.accepted_reply_id = None
    thread.class_id = next_class_id
    thread.updated_at = now

    if payload.content is not None:
        assert org is not None
        _detach_obsolete_images(db, org, "discussion_thread", thread.id, asset_ids)
        attach_assets_to_target(
            db,
            public_ids=asset_ids,
            target_type="discussion_thread",
            target_id=thread.id,
            org_id=scoped.org_id,
            actor_user_id=scoped.actor_user.id,
            actor_role=scoped.actor_user.role,
            now_utc=now,
        )

    db.commit()
    db.refresh(thread)
    return _build_thread_detail(db, scoped, thread, locked_by_contest=locked_by_contest)


def soft_delete_discussion_thread(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    reason: str | None,
    now_utc: dt.datetime,
) -> dict[str, Any]:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    thread, _locked = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if not can_delete_thread(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        author_id=thread.author_id,
    ):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only the thread author, a Teacher, or an Admin can delete this discussion",
        )

    try:
        clean_reason = normalize_optional_reason(reason)
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(thread.updated_at, now_utc)
    thread.deleted_at = now
    thread.deleted_by = scoped.actor_user.id
    thread.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="delete_thread",
        target_type="discussion_thread",
        target_id=thread.id,
        reason=clean_reason,
        metadata={
            "scope_type": thread.scope_type,
            "problem_id": thread.problem_id,
            "class_id": thread.class_id,
            "author_id": thread.author_id,
            "title": thread.title,
        },
        created_at=now,
    )

    db.commit()
    return {"id": thread.id, "deleted_at": now}


def restore_discussion_thread(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    reason: str | None,
    now_utc: dt.datetime,
) -> DiscussionThreadDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)
    if not is_admin_role(scoped.actor_user.role):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only Org Admin or Super Admin can restore discussion threads",
        )

    thread, locked_by_contest = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=True,
    )
    if thread.deleted_at is None:
        raise ApiError(409, "THREAD_NOT_DELETED", "Discussion thread is not deleted")

    try:
        clean_reason = normalize_optional_reason(reason)
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(thread.updated_at, now_utc)
    previous_deleted_by = thread.deleted_by
    thread.deleted_at = None
    thread.deleted_by = None
    thread.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="restore_thread",
        target_type="discussion_thread",
        target_id=thread.id,
        reason=clean_reason,
        metadata={
            "author_id": thread.author_id,
            "previous_deleted_by": previous_deleted_by,
            "title": thread.title,
        },
        created_at=now,
    )

    db.commit()
    db.refresh(thread)
    return _build_thread_detail(db, scoped, thread, locked_by_contest=locked_by_contest)


def set_discussion_thread_pinned(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    is_pinned: bool,
    reason: str | None,
    now_utc: dt.datetime,
) -> DiscussionThreadDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)
    if not is_teacher_or_above(scoped.actor_user.role):
        raise ApiError(403, "FORBIDDEN", "Teacher or Admin role required to pin discussions")

    thread, locked_by_contest = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=False,
    )

    try:
        clean_reason = normalize_optional_reason(reason)
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(thread.updated_at, now_utc)
    previous_pinned = bool(thread.is_pinned)
    thread.is_pinned = bool(is_pinned)
    thread.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="pin_thread" if is_pinned else "unpin_thread",
        target_type="discussion_thread",
        target_id=thread.id,
        reason=clean_reason,
        metadata={
            "previous_is_pinned": previous_pinned,
            "author_id": thread.author_id,
            "title": thread.title,
        },
        created_at=now,
    )

    db.commit()
    db.refresh(thread)
    return _build_thread_detail(db, scoped, thread, locked_by_contest=locked_by_contest)


def set_discussion_thread_locked(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    is_locked: bool,
    reason: str | None,
    now_utc: dt.datetime,
) -> DiscussionThreadDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)
    if not is_teacher_or_above(scoped.actor_user.role):
        raise ApiError(403, "FORBIDDEN", "Teacher or Admin role required to lock discussions")

    thread, locked_by_contest = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=False,
    )

    try:
        clean_reason = normalize_optional_reason(reason)
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(thread.updated_at, now_utc)
    previous_locked = bool(thread.is_locked)
    thread.is_locked = bool(is_locked)
    thread.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="lock_thread" if is_locked else "unlock_thread",
        target_type="discussion_thread",
        target_id=thread.id,
        reason=clean_reason,
        metadata={
            "previous_is_locked": previous_locked,
            "author_id": thread.author_id,
            "title": thread.title,
        },
        created_at=now,
    )

    db.commit()
    db.refresh(thread)
    return _build_thread_detail(db, scoped, thread, locked_by_contest=locked_by_contest)


def set_discussion_accepted_reply(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    reply_id: int,
    accept: bool,
    reason: str | None,
    now_utc: dt.datetime,
) -> DiscussionThreadDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    thread, locked_by_contest = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if thread.category != "qa":
        raise ApiError(
            422,
            "NOT_QA_THREAD",
            "Accepted Answer can only be marked on Q&A discussion threads",
        )
    if not can_accept_reply(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        thread_author_id=thread.author_id,
    ):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only the thread author, a Teacher, or an Admin can mark an Accepted Answer",
        )

    reply = db.get(DiscussionReply, reply_id)
    if reply is None or reply.org_id != scoped.org_id or reply.thread_id != thread.id:
        raise ApiError(404, "REPLY_NOT_FOUND", "Discussion reply not found")
    if accept and reply.deleted_at is not None:
        raise ApiError(404, "REPLY_NOT_FOUND", "Discussion reply not found")

    try:
        clean_reason = normalize_optional_reason(reason)
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    previous_accepted_id = thread.accepted_reply_id
    if not accept and previous_accepted_id is not None and previous_accepted_id != reply.id:
        raise ApiError(
            409,
            "REPLY_NOT_ACCEPTED",
            "Specified reply is not the currently accepted answer",
        )

    now = _next_updated_at(thread.updated_at, now_utc)
    if accept:
        thread.accepted_reply_id = reply.id
        thread.updated_at = now
        record_moderation_log(
            db,
            org_id=scoped.org_id,
            actor_user_id=scoped.actor_user.id,
            action="accept_reply",
            target_type="discussion_reply",
            target_id=reply.id,
            reason=clean_reason,
            metadata={
                "thread_id": thread.id,
                "previous_accepted_reply_id": previous_accepted_id,
                "reply_author_id": reply.author_id,
                "by_moderator": is_teacher_or_above(scoped.actor_user.role),
            },
            created_at=now,
        )
    elif previous_accepted_id == reply.id:
        thread.accepted_reply_id = None
        thread.updated_at = now
        record_moderation_log(
            db,
            org_id=scoped.org_id,
            actor_user_id=scoped.actor_user.id,
            action="clear_accepted_reply",
            target_type="discussion_reply",
            target_id=reply.id,
            reason=clean_reason,
            metadata={
                "thread_id": thread.id,
                "previous_accepted_reply_id": previous_accepted_id,
                "reply_author_id": reply.author_id,
                "by_moderator": is_teacher_or_above(scoped.actor_user.role),
            },
            created_at=now,
        )

    db.commit()
    db.refresh(thread)
    return _build_thread_detail(db, scoped, thread, locked_by_contest=locked_by_contest)


def toggle_discussion_thread_upvote(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    upvote: bool,
    now_utc: dt.datetime,
) -> DiscussionUpvoteResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    thread, _locked = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        allow_deleted_for_admin=False,
    )
    now = normalize_utc_naive(now_utc)
    upvoted, count = toggle_content_upvote(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="discussion_thread",
        target_id=thread.id,
        upvote=upvote,
        now_utc=now,
    )
    db.commit()
    return DiscussionUpvoteResponse(
        target_type="discussion_thread",
        target_id=thread.id,
        upvoted=upvoted,
        upvote_count=count,
    )


def list_discussion_replies(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    include_deleted: bool = False,
    now_utc: dt.datetime,
) -> DiscussionReplyListResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    admin = is_admin_role(scoped.actor_user.role)
    if include_deleted and not admin:
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only Org Admin or Super Admin may include deleted replies",
        )

    thread, _locked = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        allow_deleted_for_admin=True,
    )

    rows = (
        db.execute(
            select(DiscussionReply)
            .where(
                DiscussionReply.thread_id == thread.id,
                DiscussionReply.org_id == scoped.org_id,
            )
            .order_by(DiscussionReply.created_at.asc(), DiscussionReply.id.asc())
        )
        .scalars()
        .all()
    )

    actor_id = scoped.actor_user.id
    actor_role = scoped.actor_user.role
    thread_deleted = thread.deleted_at is not None
    thread_locked = bool(thread.is_locked)
    can_accept_in_thread = (
        not thread_deleted
        and thread.category == "qa"
        and can_accept_reply(
            actor_user_id=actor_id,
            actor_role=actor_role,
            thread_author_id=thread.author_id,
        )
    )

    user_ids: set[int] = set()
    reply_ids: list[int] = []
    roots: list[DiscussionReply] = []
    children_by_root: dict[int, list[DiscussionReply]] = defaultdict(list)

    for reply in rows:
        reply_ids.append(reply.id)
        user_ids.add(reply.author_id)
        if reply.reply_to_user_id is not None:
            user_ids.add(reply.reply_to_user_id)
        if reply.root_reply_id is None:
            roots.append(reply)
        else:
            children_by_root[int(reply.root_reply_id)].append(reply)

    users_map = _load_users_map(db, user_ids)
    upvoted_ids = get_user_upvoted_target_ids(
        db,
        org_id=scoped.org_id,
        user_id=actor_id,
        target_type="discussion_reply",
        target_ids=reply_ids,
    )

    total_active_count = sum(1 for r in rows if r.deleted_at is None)
    items: list[DiscussionReplyItem] = []

    for root in roots:
        raw_children = children_by_root.get(root.id, [])
        visible_children: list[DiscussionReplyChildItem] = []
        has_live_child = False

        for child in raw_children:
            child_deleted = child.deleted_at is not None
            if not child_deleted:
                has_live_child = True
            if child_deleted and not include_deleted:
                continue
            reply_to_summary = (
                _to_author_summary(users_map.get(child.reply_to_user_id), child.reply_to_user_id)
                if child.reply_to_user_id is not None
                else None
            )
            visible_children.append(
                DiscussionReplyChildItem(
                    id=child.id,
                    thread_id=child.thread_id,
                    root_reply_id=root.id,
                    author=_to_author_summary(users_map.get(child.author_id), child.author_id),
                    reply_to_user=reply_to_summary,
                    content=DELETED_REPLY_TOMBSTONE if child_deleted else child.content,
                    upvote_count=int(child.upvote_count),
                    my_upvoted=(not child_deleted) and (child.id in upvoted_ids),
                    is_accepted=(not child_deleted) and (thread.accepted_reply_id == child.id),
                    is_deleted=child_deleted,
                    deleted_at=child.deleted_at,
                    created_at=child.created_at,
                    updated_at=child.updated_at,
                    can_edit=(
                        not child_deleted
                        and not thread_deleted
                        and not thread_locked
                        and can_edit_reply(
                            actor_user_id=actor_id,
                            actor_role=actor_role,
                            author_id=child.author_id,
                        )
                    ),
                    can_delete=(
                        not child_deleted
                        and not thread_deleted
                        and can_delete_reply(
                            actor_user_id=actor_id,
                            actor_role=actor_role,
                            author_id=child.author_id,
                        )
                    ),
                    can_restore=child_deleted and admin,
                    can_accept=(not child_deleted) and can_accept_in_thread,
                )
            )

        root_deleted = root.deleted_at is not None
        if root_deleted and not has_live_child and not include_deleted:
            continue

        items.append(
            DiscussionReplyItem(
                id=root.id,
                thread_id=root.thread_id,
                root_reply_id=None,
                author=_to_author_summary(users_map.get(root.author_id), root.author_id),
                content=DELETED_REPLY_TOMBSTONE if root_deleted else root.content,
                upvote_count=int(root.upvote_count),
                my_upvoted=(not root_deleted) and (root.id in upvoted_ids),
                is_accepted=(not root_deleted) and (thread.accepted_reply_id == root.id),
                is_deleted=root_deleted,
                deleted_at=root.deleted_at,
                created_at=root.created_at,
                updated_at=root.updated_at,
                can_edit=(
                    not root_deleted
                    and not thread_deleted
                    and not thread_locked
                    and can_edit_reply(
                        actor_user_id=actor_id,
                        actor_role=actor_role,
                        author_id=root.author_id,
                    )
                ),
                can_delete=(
                    not root_deleted
                    and not thread_deleted
                    and can_delete_reply(
                        actor_user_id=actor_id,
                        actor_role=actor_role,
                        author_id=root.author_id,
                    )
                ),
                can_restore=root_deleted and admin,
                can_accept=(not root_deleted) and can_accept_in_thread,
                replies=visible_children,
            )
        )

    return DiscussionReplyListResponse(
        thread_id=thread.id,
        accepted_reply_id=thread.accepted_reply_id,
        total_active_count=total_active_count,
        items=items,
    )


def _reply_to_item(
    db: Session,
    scoped: OrgScopedAuthContext,
    thread: DiscussionThread,
    reply: DiscussionReply,
    *,
    my_upvoted: bool = False,
) -> DiscussionReplyItem:
    actor_id = scoped.actor_user.id
    actor_role = scoped.actor_user.role
    author_row = db.get(User, reply.author_id)
    reply_to_row = (
        db.get(User, reply.reply_to_user_id) if reply.reply_to_user_id is not None else None
    )
    is_deleted = reply.deleted_at is not None
    thread_deleted = thread.deleted_at is not None
    thread_locked = bool(thread.is_locked)
    can_accept_in_thread = (
        not is_deleted
        and not thread_deleted
        and thread.category == "qa"
        and can_accept_reply(
            actor_user_id=actor_id,
            actor_role=actor_role,
            thread_author_id=thread.author_id,
        )
    )
    return DiscussionReplyItem(
        id=reply.id,
        thread_id=reply.thread_id,
        root_reply_id=reply.root_reply_id,
        author=_to_author_summary(author_row, reply.author_id),
        reply_to_user=(
            _to_author_summary(reply_to_row, reply.reply_to_user_id)
            if reply.reply_to_user_id is not None
            else None
        ),
        content=DELETED_REPLY_TOMBSTONE if is_deleted else reply.content,
        upvote_count=int(reply.upvote_count),
        my_upvoted=(not is_deleted) and my_upvoted,
        is_accepted=(not is_deleted) and (thread.accepted_reply_id == reply.id),
        is_deleted=is_deleted,
        deleted_at=reply.deleted_at,
        created_at=reply.created_at,
        updated_at=reply.updated_at,
        can_edit=(
            not is_deleted
            and not thread_deleted
            and not thread_locked
            and can_edit_reply(
                actor_user_id=actor_id,
                actor_role=actor_role,
                author_id=reply.author_id,
            )
        ),
        can_delete=(
            not is_deleted
            and not thread_deleted
            and can_delete_reply(
                actor_user_id=actor_id,
                actor_role=actor_role,
                author_id=reply.author_id,
            )
        ),
        can_restore=is_deleted and is_admin_role(actor_role),
        can_accept=can_accept_in_thread,
        replies=[],
    )


def create_discussion_reply(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    payload: CreateDiscussionReplyRequest,
    now_utc: dt.datetime,
) -> DiscussionReplyItem:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    try:
        content = normalize_reply_content(payload.content)
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    asset_ids = _validate_ugc_or_422(content)
    assert_org_active_for_execution(
        db,
        scoped.org_id,
        lock_share=not bool(asset_ids),
        lock_update=bool(asset_ids),
    )

    thread, _locked = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if thread.is_locked:
        raise ApiError(403, "THREAD_LOCKED", "This discussion thread is locked")

    root_reply_id: int | None = None
    reply_to_user_id: int | None = None
    if payload.parent_reply_id is not None:
        parent = db.get(DiscussionReply, payload.parent_reply_id)
        if (
            parent is None
            or parent.org_id != scoped.org_id
            or parent.thread_id != thread.id
            or parent.deleted_at is not None
        ):
            raise ApiError(404, "REPLY_NOT_FOUND", "Parent discussion reply not found")
        if parent.root_reply_id is None:
            root_reply_id = parent.id
        else:
            root_reply_id = int(parent.root_reply_id)
        reply_to_user_id = parent.author_id

    now = normalize_utc_naive(now_utc)
    reply = DiscussionReply(
        org_id=scoped.org_id,
        thread_id=thread.id,
        author_id=scoped.actor_user.id,
        root_reply_id=root_reply_id,
        reply_to_user_id=reply_to_user_id,
        content=content,
        upvote_count=0,
        created_at=now,
        updated_at=now,
    )
    db.add(reply)
    db.flush()

    thread.reply_count = int(thread.reply_count) + 1
    thread.last_activity_at = _next_updated_at(thread.last_activity_at, now)

    if asset_ids:
        attach_assets_to_target(
            db,
            public_ids=asset_ids,
            target_type="discussion_reply",
            target_id=reply.id,
            org_id=scoped.org_id,
            actor_user_id=scoped.actor_user.id,
            actor_role=scoped.actor_user.role,
            now_utc=now,
        )

    db.commit()
    db.refresh(reply)
    return _reply_to_item(db, scoped, thread, reply)


def _load_reply_for_update(
    db: Session,
    *,
    org_id: int,
    thread_id: int,
    reply_id: int,
    allow_deleted: bool = False,
) -> DiscussionReply:
    stmt = select(DiscussionReply).where(
        DiscussionReply.id == reply_id,
        DiscussionReply.org_id == org_id,
        DiscussionReply.thread_id == thread_id,
    )
    stmt = stmt.execution_options(populate_existing=True)
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    reply = db.execute(stmt).scalar_one_or_none()
    if reply is None:
        raise ApiError(404, "REPLY_NOT_FOUND", "Discussion reply not found")
    if reply.deleted_at is not None and not allow_deleted:
        raise ApiError(404, "REPLY_NOT_FOUND", "Discussion reply not found")
    return reply


def update_discussion_reply(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    reply_id: int,
    payload: UpdateDiscussionReplyRequest,
    now_utc: dt.datetime,
) -> DiscussionReplyItem:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    org = assert_org_active_for_execution(db, scoped.org_id, lock_update=True)

    thread, _locked = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if thread.is_locked:
        raise ApiError(403, "THREAD_LOCKED", "This discussion thread is locked")

    reply = _load_reply_for_update(
        db,
        org_id=scoped.org_id,
        thread_id=thread.id,
        reply_id=reply_id,
        allow_deleted=False,
    )
    if not can_edit_reply(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        author_id=reply.author_id,
    ):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only the reply author or an admin can edit this reply",
        )

    if payload.expected_updated_at is not None:
        expected_ts = normalize_utc_naive(payload.expected_updated_at)
        current_ts = normalize_utc_naive(reply.updated_at)
        if expected_ts != current_ts:
            raise ApiError(
                409,
                "REPLY_CONFLICT",
                "Reply was modified by another user or moderator; reload before saving",
                extra={"current_updated_at": current_ts.isoformat()},
            )

    try:
        content = normalize_reply_content(payload.content)
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc
    asset_ids = _validate_ugc_or_422(content)

    now = _next_updated_at(reply.updated_at, now_utc)
    reply.content = content
    reply.updated_at = now

    assert org is not None
    _detach_obsolete_images(db, org, "discussion_reply", reply.id, asset_ids)
    attach_assets_to_target(
        db,
        public_ids=asset_ids,
        target_type="discussion_reply",
        target_id=reply.id,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        now_utc=now,
    )

    db.commit()
    db.refresh(reply)
    upvoted_ids = get_user_upvoted_target_ids(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="discussion_reply",
        target_ids=[reply.id],
    )
    return _reply_to_item(db, scoped, thread, reply, my_upvoted=reply.id in upvoted_ids)


def soft_delete_discussion_reply(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    reply_id: int,
    reason: str | None,
    now_utc: dt.datetime,
) -> dict[str, Any]:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    thread, _locked = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    reply = _load_reply_for_update(
        db,
        org_id=scoped.org_id,
        thread_id=thread.id,
        reply_id=reply_id,
        allow_deleted=False,
    )
    if not can_delete_reply(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        author_id=reply.author_id,
    ):
        raise ApiError(403, "FORBIDDEN", "Insufficient permissions to delete this reply")

    try:
        clean_reason = normalize_optional_reason(reason)
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(reply.updated_at, now_utc)
    reply.deleted_at = now
    reply.deleted_by = scoped.actor_user.id
    reply.updated_at = now

    thread.reply_count = max(0, int(thread.reply_count) - 1)
    cleared_accepted = False
    if thread.accepted_reply_id == reply.id:
        thread.accepted_reply_id = None
        cleared_accepted = True

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="delete_reply",
        target_type="discussion_reply",
        target_id=reply.id,
        reason=clean_reason,
        metadata={
            "thread_id": thread.id,
            "author_id": reply.author_id,
            "root_reply_id": reply.root_reply_id,
            "cleared_accepted": cleared_accepted,
        },
        created_at=now,
    )

    db.commit()
    return {
        "id": reply.id,
        "thread_id": thread.id,
        "deleted_at": now,
        "reply_count": int(thread.reply_count),
    }


def restore_discussion_reply(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    reply_id: int,
    reason: str | None,
    now_utc: dt.datetime,
) -> DiscussionReplyItem:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)
    if not is_admin_role(scoped.actor_user.role):
        raise ApiError(
            403,
            "FORBIDDEN",
            "Only Org Admin or Super Admin can restore discussion replies",
        )

    thread, _locked = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        for_update=True,
        allow_deleted_for_admin=True,
    )
    reply = _load_reply_for_update(
        db,
        org_id=scoped.org_id,
        thread_id=thread.id,
        reply_id=reply_id,
        allow_deleted=True,
    )
    if reply.deleted_at is None:
        raise ApiError(409, "REPLY_NOT_DELETED", "Discussion reply is not deleted")

    try:
        clean_reason = normalize_optional_reason(reason)
    except DiscussionValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(reply.updated_at, now_utc)
    previous_deleted_by = reply.deleted_by
    reply.deleted_at = None
    reply.deleted_by = None
    reply.updated_at = now
    thread.reply_count = int(thread.reply_count) + 1

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="restore_reply",
        target_type="discussion_reply",
        target_id=reply.id,
        reason=clean_reason,
        metadata={
            "thread_id": thread.id,
            "author_id": reply.author_id,
            "previous_deleted_by": previous_deleted_by,
        },
        created_at=now,
    )

    db.commit()
    db.refresh(reply)
    upvoted_ids = get_user_upvoted_target_ids(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="discussion_reply",
        target_ids=[reply.id],
    )
    return _reply_to_item(db, scoped, thread, reply, my_upvoted=reply.id in upvoted_ids)


def toggle_discussion_reply_upvote(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    thread_id: int,
    reply_id: int,
    upvote: bool,
    now_utc: dt.datetime,
) -> DiscussionUpvoteResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    thread, _locked = _load_thread_for_read(
        db,
        scoped,
        thread_id,
        now_utc=now_utc,
        allow_deleted_for_admin=False,
    )
    reply = db.get(DiscussionReply, reply_id)
    if (
        reply is None
        or reply.org_id != scoped.org_id
        or reply.thread_id != thread.id
        or reply.deleted_at is not None
    ):
        raise ApiError(404, "REPLY_NOT_FOUND", "Discussion reply not found")

    now = normalize_utc_naive(now_utc)
    upvoted, count = toggle_content_upvote(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="discussion_reply",
        target_id=reply.id,
        upvote=upvote,
        now_utc=now,
    )
    db.commit()
    return DiscussionUpvoteResponse(
        target_type="discussion_reply",
        target_id=reply.id,
        upvoted=upvoted,
        upvote_count=count,
    )
