from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from sqlalchemy import and_, delete, exists, func, or_, select, text
from sqlalchemy.orm import Session

from app.core.clock import normalize_utc_naive
from app.models.community import (
    CodeTemplate,
    CodeTemplateRevision,
    CodeTemplateTopicTag,
    TemplateComment,
)
from app.models.org_user import User
from app.models.problem import MediaAsset, TopicTag
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.contests.service import get_active_exam_lock_status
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
    extract_asset_public_ids,
)
from app.modules.templates.domain import (
    ALLOWED_TEMPLATE_SORTS,
    ALLOWED_VISIBILITY_FILTERS,
    TemplateValidationError,
    can_delete_comment,
    can_delete_template,
    can_edit_template,
    can_view_template,
    is_admin_role,
    is_teacher_or_above,
    normalize_comment_content,
    normalize_free_tags,
    normalize_optional_change_note,
    normalize_optional_reason,
    normalize_required_reason,
    normalize_template_notes,
    normalize_template_title,
    normalize_topic_tag_ids,
    should_auto_verify,
    validate_template_code,
    validate_template_language,
    validate_template_visibility,
)
from app.modules.templates.schemas import (
    CodeTemplateDetailResponse,
    CodeTemplateListResponse,
    CodeTemplateRevisionItem,
    CodeTemplateRevisionListResponse,
    CodeTemplateSummary,
    CreateCodeTemplateRequest,
    CreateTemplateCommentRequest,
    TemplateAuthorSummary,
    TemplateCommentItem,
    TemplateCommentListResponse,
    TemplateCommentReplyItem,
    TemplateTopicTagItem,
    UpdateCodeTemplateRequest,
    UpvoteStateResponse,
)

DELETED_COMMENT_TOMBSTONE = "[Deleted]"


def _authorize_code_template_asset(
    db: Session,
    ctx: AuthContext,
    asset: MediaAsset,
    _now_utc: dt.datetime,
) -> bool:
    if asset.attached_target_id is None or asset.org_id is None:
        return False
    template = db.get(CodeTemplate, asset.attached_target_id)
    if template is None or template.org_id != asset.org_id:
        return False
    effective_org_id = asset.org_id if (ctx.is_super_admin and not ctx.is_acting_org) else ctx.effective_org_id
    return can_view_template(
        actor_user_id=ctx.actor_user.id,
        actor_role=ctx.actor_user.role,
        effective_org_id=effective_org_id,
        template_org_id=template.org_id,
        author_id=template.author_id,
        visibility=template.visibility,
        deleted_at=template.deleted_at,
    )


def _authorize_template_comment_asset(
    db: Session,
    ctx: AuthContext,
    asset: MediaAsset,
    _now_utc: dt.datetime,
) -> bool:
    if asset.attached_target_id is None or asset.org_id is None:
        return False
    comment = db.get(TemplateComment, asset.attached_target_id)
    if comment is None or comment.org_id != asset.org_id:
        return False
    if comment.deleted_at is not None and not is_admin_role(ctx.actor_user.role):
        return False
    template = db.get(CodeTemplate, comment.template_id)
    if template is None or template.org_id != asset.org_id:
        return False
    effective_org_id = asset.org_id if (ctx.is_super_admin and not ctx.is_acting_org) else ctx.effective_org_id
    return can_view_template(
        actor_user_id=ctx.actor_user.id,
        actor_role=ctx.actor_user.role,
        effective_org_id=effective_org_id,
        template_org_id=template.org_id,
        author_id=template.author_id,
        visibility=template.visibility,
        deleted_at=template.deleted_at,
    )


def register_template_asset_authorizers() -> None:
    register_asset_target_authorizer("code_template", _authorize_code_template_asset)
    register_asset_target_authorizer("template_comment", _authorize_template_comment_asset)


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
            "Code Templates are disabled during an active Exam Mode contest",
            extra={"contest_id": lock_status.contest_id},
        )


def _to_author_summary(user: User | None, fallback_id: int) -> TemplateAuthorSummary:
    if user is None:
        return TemplateAuthorSummary(
            id=fallback_id,
            username=f"user_{fallback_id}",
            display_name=f"User #{fallback_id}",
            role="student",
            status="disabled",
        )
    return TemplateAuthorSummary(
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


def _load_template_tags_map(
    db: Session, template_ids: list[int]
) -> dict[int, list[TemplateTopicTagItem]]:
    if not template_ids:
        return {}
    rows = db.execute(
        select(CodeTemplateTopicTag.template_id, TopicTag)
        .join(TopicTag, TopicTag.id == CodeTemplateTopicTag.tag_id)
        .where(CodeTemplateTopicTag.template_id.in_(template_ids))
        .order_by(TopicTag.sort_order.asc(), TopicTag.id.asc())
    ).all()
    grouped: dict[int, list[TemplateTopicTagItem]] = defaultdict(list)
    for tpl_id, tag in rows:
        grouped[int(tpl_id)].append(
            TemplateTopicTagItem(id=tag.id, slug=tag.slug, name=tag.name)
        )
    return grouped


def _load_template_comment_counts(db: Session, template_ids: list[int]) -> dict[int, int]:
    if not template_ids:
        return {}
    rows = db.execute(
        select(TemplateComment.template_id, func.count(TemplateComment.id))
        .where(
            TemplateComment.template_id.in_(template_ids),
            TemplateComment.deleted_at.is_(None),
        )
        .group_by(TemplateComment.template_id)
    ).all()
    return {int(tpl_id): int(cnt) for tpl_id, cnt in rows}


def _load_valid_topic_tags(db: Session, tag_ids: list[int]) -> list[TopicTag]:
    rows = db.execute(
        select(TopicTag).where(TopicTag.id.in_(tag_ids)).order_by(TopicTag.sort_order.asc(), TopicTag.id.asc())
    ).scalars().all()
    if len(rows) != len(tag_ids):
        raise ApiError(422, "INVALID_TOPIC_TAGS", "One or more topic_tag_ids do not exist")
    return list(rows)


def _resolve_tag_filter_ids(db: Session, tag_id: int) -> set[int]:
    children = db.execute(
        select(TopicTag.id).where(TopicTag.parent_id == tag_id)
    ).scalars().all()
    return {tag_id, *(int(cid) for cid in children)}


def _build_template_search_clause(db: Session, raw_q: str) -> Any:
    trimmed = raw_q.strip()
    ft_query = build_ngram_boolean_query(trimmed)
    if is_mysql_session(db) and ft_query is not None:
        return text(
            "MATCH(code_templates.title, code_templates.notes, code_templates.free_tags_text) "
            "AGAINST (:tpl_ft_query IN BOOLEAN MODE)"
        ).bindparams(tpl_ft_query=ft_query)
    pattern = f"%{escape_like_pattern(trimmed)}%"
    return or_(
        CodeTemplate.title.ilike(pattern, escape="\\"),
        func.coalesce(CodeTemplate.notes, "").ilike(pattern, escape="\\"),
        CodeTemplate.free_tags_text.ilike(pattern, escape="\\"),
    )


def _build_free_tag_clause(db: Session, raw_free_tag: str) -> Any:
    normalized = raw_free_tag.strip().lower()
    if is_mysql_session(db):
        return text(
            "JSON_CONTAINS(CAST(LOWER(CAST(code_templates.free_tags_json AS CHAR)) AS JSON), JSON_QUOTE(:free_tag_q))"
        ).bindparams(free_tag_q=normalized)
    pattern = f"%{escape_like_pattern(normalized)}%"
    return func.lower(CodeTemplate.free_tags_text).like(pattern, escape="\\")


def _next_updated_at(previous: dt.datetime | None, now: dt.datetime) -> dt.datetime:
    normalized_now = normalize_utc_naive(now)
    if previous is None:
        return normalized_now
    normalized_prev = normalize_utc_naive(previous)
    if normalized_now <= normalized_prev:
        return normalized_prev + dt.timedelta(milliseconds=1)
    return normalized_now


def _load_template_for_read(
    db: Session,
    scoped: OrgScopedAuthContext,
    template_id: int,
    *,
    for_update: bool = False,
    allow_deleted_for_admin: bool = True,
) -> CodeTemplate:
    stmt = select(CodeTemplate).where(CodeTemplate.id == template_id)
    if for_update:
        stmt = stmt.execution_options(populate_existing=True)
        if is_mysql_session(db):
            stmt = stmt.with_for_update()
    template = db.execute(stmt).scalar_one_or_none()
    if template is None:
        raise ApiError(404, "TEMPLATE_NOT_FOUND", "Code template not found")
    if template.org_id != scoped.org_id:
        raise ApiError(404, "TEMPLATE_NOT_FOUND", "Code template not found")
    if template.deleted_at is not None and not (
        allow_deleted_for_admin and is_admin_role(scoped.actor_user.role)
    ):
        raise ApiError(404, "TEMPLATE_NOT_FOUND", "Code template not found")
    if not can_view_template(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        effective_org_id=scoped.org_id,
        template_org_id=template.org_id,
        author_id=template.author_id,
        visibility=template.visibility,
        deleted_at=template.deleted_at,
    ):
        raise ApiError(404, "TEMPLATE_NOT_FOUND", "Code template not found")
    return template


def _build_template_detail(
    db: Session,
    scoped: OrgScopedAuthContext,
    template: CodeTemplate,
) -> CodeTemplateDetailResponse:
    user_ids = {template.author_id}
    if template.verified_by is not None:
        user_ids.add(template.verified_by)
    users_map = _load_users_map(db, user_ids)
    tags_map = _load_template_tags_map(db, [template.id])
    comment_counts = _load_template_comment_counts(db, [template.id])
    revision_count = int(
        db.execute(
            select(func.count(CodeTemplateRevision.id)).where(
                CodeTemplateRevision.template_id == template.id
            )
        ).scalar_one()
    )
    upvoted_ids = get_user_upvoted_target_ids(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="code_template",
        target_ids=[template.id],
    )
    actor_role = scoped.actor_user.role
    actor_id = scoped.actor_user.id
    is_deleted = template.deleted_at is not None
    verifier = users_map.get(template.verified_by) if template.verified_by is not None else None

    return CodeTemplateDetailResponse(
        id=template.id,
        org_id=template.org_id,
        title=template.title,
        language=template.language,
        code=template.code,
        notes=template.notes,
        topic_tags=tags_map.get(template.id, []),
        free_tags=list(template.free_tags_json or []),
        visibility="org_shared" if template.visibility == "org_shared" else "private",
        is_verified=bool(template.is_verified),
        verified_by=template.verified_by,
        verified_by_display_name=verifier.display_name if verifier is not None else None,
        verified_at=template.verified_at,
        current_revision_no=int(template.current_revision_no),
        revision_count=revision_count,
        upvote_count=int(template.upvote_count),
        my_upvoted=template.id in upvoted_ids,
        comment_count=comment_counts.get(template.id, 0),
        author=_to_author_summary(users_map.get(template.author_id), template.author_id),
        deleted_at=template.deleted_at,
        deleted_by=template.deleted_by,
        created_at=template.created_at,
        updated_at=template.updated_at,
        can_edit=not is_deleted and can_edit_template(
            actor_user_id=actor_id, actor_role=actor_role, author_id=template.author_id
        ),
        can_delete=not is_deleted and can_delete_template(
            actor_user_id=actor_id, actor_role=actor_role, author_id=template.author_id
        ),
        can_verify=not is_deleted and template.visibility == "org_shared" and is_teacher_or_above(actor_role),
        can_demote=not is_deleted and template.visibility == "org_shared" and is_teacher_or_above(actor_role),
        can_restore=is_deleted and is_admin_role(actor_role),
    )


def _validate_ugc_or_422(content: str | None) -> tuple[str, ...]:
    try:
        res = validate_ugc_markdown(content, max_images=DEFAULT_MAX_UGC_IMAGES)
    except UgcMarkdownError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc
    return res.asset_public_ids


def _notes_excerpt(notes: str | None, max_len: int = 180) -> str | None:
    if not notes:
        return None
    flat = " ".join(notes.split())
    if not flat:
        return None
    return flat if len(flat) <= max_len else f"{flat[: max_len - 1]}…"


def list_code_templates(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    now_utc: dt.datetime,
    q: str | None = None,
    language: str | None = None,
    topic_tag_id: int | None = None,
    free_tag: str | None = None,
    visibility: str = "all",
    verified_only: bool = False,
    author_id: int | None = None,
    sort: str = "updated",
    include_deleted: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> CodeTemplateListResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)

    vis_filter = visibility.strip().lower()
    if vis_filter not in ALLOWED_VISIBILITY_FILTERS:
        raise ApiError(422, "INVALID_VISIBILITY", "visibility must be 'all', 'org_shared', or 'private'")
    sort_key = sort.strip().lower()
    if sort_key not in ALLOWED_TEMPLATE_SORTS:
        raise ApiError(422, "INVALID_SORT", "sort must be 'updated', 'upvotes', or 'verified'")
    if include_deleted and not is_admin_role(scoped.actor_user.role):
        raise ApiError(403, "FORBIDDEN", "Only Org Admin or Super Admin may include deleted templates")

    filters: list[Any] = [CodeTemplate.org_id == scoped.org_id]
    if not include_deleted:
        filters.append(CodeTemplate.deleted_at.is_(None))

    admin = is_admin_role(scoped.actor_user.role)
    if vis_filter == "org_shared":
        filters.append(CodeTemplate.visibility == "org_shared")
    elif vis_filter == "private":
        filters.append(CodeTemplate.visibility == "private")
        if not admin:
            filters.append(CodeTemplate.author_id == scoped.actor_user.id)
    else:
        if not admin:
            filters.append(
                or_(
                    CodeTemplate.visibility == "org_shared",
                    and_(
                        CodeTemplate.visibility == "private",
                        CodeTemplate.author_id == scoped.actor_user.id,
                    ),
                )
            )

    if language:
        try:
            valid_lang = validate_template_language(language)
        except TemplateValidationError as exc:
            raise ApiError(422, exc.code, exc.detail) from exc
        filters.append(CodeTemplate.language == valid_lang)

    if verified_only:
        filters.append(CodeTemplate.is_verified.is_(True))

    if author_id is not None:
        filters.append(CodeTemplate.author_id == author_id)

    if topic_tag_id is not None:
        tag_group = _resolve_tag_filter_ids(db, topic_tag_id)
        filters.append(
            exists(
                select(1).where(
                    CodeTemplateTopicTag.template_id == CodeTemplate.id,
                    CodeTemplateTopicTag.tag_id.in_(tag_group),
                )
            )
        )

    if free_tag and free_tag.strip():
        filters.append(_build_free_tag_clause(db, free_tag))

    if q and q.strip():
        filters.append(_build_template_search_clause(db, q))

    total = int(
        db.execute(select(func.count(CodeTemplate.id)).where(*filters)).scalar_one()
    )

    if sort_key == "upvotes":
        order_cols = (
            CodeTemplate.upvote_count.desc(),
            CodeTemplate.updated_at.desc(),
            CodeTemplate.id.desc(),
        )
    elif sort_key == "verified":
        order_cols = (
            CodeTemplate.is_verified.desc(),
            CodeTemplate.upvote_count.desc(),
            CodeTemplate.updated_at.desc(),
            CodeTemplate.id.desc(),
        )
    else:
        order_cols = (CodeTemplate.updated_at.desc(), CodeTemplate.id.desc())

    offset = (page - 1) * page_size
    templates = db.execute(
        select(CodeTemplate)
        .where(*filters)
        .order_by(*order_cols)
        .offset(offset)
        .limit(page_size)
    ).scalars().all()

    template_ids = [t.id for t in templates]
    author_ids = {t.author_id for t in templates}
    users_map = _load_users_map(db, author_ids)
    tags_map = _load_template_tags_map(db, template_ids)
    comment_counts = _load_template_comment_counts(db, template_ids)
    upvoted_ids = get_user_upvoted_target_ids(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="code_template",
        target_ids=template_ids,
    )

    return CodeTemplateListResponse(
        items=[
            CodeTemplateSummary(
                id=t.id,
                org_id=t.org_id,
                title=t.title,
                language=t.language,
                notes_excerpt=_notes_excerpt(t.notes),
                topic_tags=tags_map.get(t.id, []),
                free_tags=list(t.free_tags_json or []),
                visibility="org_shared" if t.visibility == "org_shared" else "private",
                is_verified=bool(t.is_verified),
                verified_by=t.verified_by,
                verified_at=t.verified_at,
                current_revision_no=int(t.current_revision_no),
                upvote_count=int(t.upvote_count),
                my_upvoted=t.id in upvoted_ids,
                comment_count=comment_counts.get(t.id, 0),
                author=_to_author_summary(users_map.get(t.author_id), t.author_id),
                deleted_at=t.deleted_at,
                created_at=t.created_at,
                updated_at=t.updated_at,
            )
            for t in templates
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


def create_code_template(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    payload: CreateCodeTemplateRequest,
    now_utc: dt.datetime,
) -> CodeTemplateDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)

    try:
        title = normalize_template_title(payload.title)
        language = validate_template_language(payload.language)
        code = validate_template_code(payload.code)
        notes = normalize_template_notes(payload.notes)
        visibility = validate_template_visibility(payload.visibility)
        topic_tag_ids = normalize_topic_tag_ids(payload.topic_tag_ids)
        free_tags, free_tags_text = normalize_free_tags(payload.free_tags)
        change_note = normalize_optional_change_note(payload.change_note) or "Initial revision"
    except TemplateValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    asset_ids = _validate_ugc_or_422(notes)
    assert_org_active_for_execution(
        db,
        scoped.org_id,
        lock_share=not bool(asset_ids),
        lock_update=bool(asset_ids),
    )
    _load_valid_topic_tags(db, topic_tag_ids)

    now = normalize_utc_naive(now_utc)
    auto_verified = should_auto_verify(scoped.actor_user.role, visibility)

    template = CodeTemplate(
        org_id=scoped.org_id,
        author_id=scoped.actor_user.id,
        title=title,
        language=language,
        code=code,
        notes=notes,
        free_tags_json=free_tags,
        free_tags_text=free_tags_text,
        visibility=visibility,
        is_verified=auto_verified,
        verified_by=scoped.actor_user.id if auto_verified else None,
        verified_at=now if auto_verified else None,
        current_revision_no=1,
        upvote_count=0,
        created_at=now,
        updated_at=now,
    )
    db.add(template)
    db.flush()

    for tag_id in topic_tag_ids:
        db.add(CodeTemplateTopicTag(template_id=template.id, tag_id=tag_id))

    db.add(
        CodeTemplateRevision(
            org_id=scoped.org_id,
            template_id=template.id,
            revision_no=1,
            editor_id=scoped.actor_user.id,
            title=title,
            language=language,
            code=code,
            notes=notes,
            change_note=change_note,
            created_at=now,
        )
    )

    if asset_ids:
        attach_assets_to_target(
            db,
            public_ids=asset_ids,
            target_type="code_template",
            target_id=template.id,
            org_id=scoped.org_id,
            actor_user_id=scoped.actor_user.id,
            actor_role=scoped.actor_user.role,
            now_utc=now,
        )

    db.commit()
    db.refresh(template)
    return _build_template_detail(db, scoped, template)


def get_code_template_detail(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    now_utc: dt.datetime,
) -> CodeTemplateDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    template = _load_template_for_read(db, scoped, template_id, allow_deleted_for_admin=True)
    return _build_template_detail(db, scoped, template)


def update_code_template(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    payload: UpdateCodeTemplateRequest,
    now_utc: dt.datetime,
) -> CodeTemplateDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    needs_org_storage_lock = (
        not payload.clear_notes
        and payload.notes is not None
        and bool(extract_asset_public_ids([payload.notes]))
    )
    assert_org_active_for_execution(
        db,
        scoped.org_id,
        lock_share=not needs_org_storage_lock,
        lock_update=needs_org_storage_lock,
    )

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if not can_edit_template(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        author_id=template.author_id,
    ):
        raise ApiError(403, "FORBIDDEN", "Only the template author or an admin can edit this template")

    if payload.expected_updated_at is not None:
        expected_ts = normalize_utc_naive(payload.expected_updated_at)
        current_ts = normalize_utc_naive(template.updated_at)
        if expected_ts != current_ts:
            raise ApiError(
                409,
                "TEMPLATE_CONFLICT",
                "Template was modified by another user or moderator; reload before saving",
                extra={
                    "current_updated_at": current_ts.isoformat(),
                    "current_visibility": template.visibility,
                    "current_revision_no": int(template.current_revision_no),
                },
            )

    try:
        next_title = (
            normalize_template_title(payload.title)
            if payload.title is not None
            else template.title
        )
        next_language = (
            validate_template_language(payload.language)
            if payload.language is not None
            else template.language
        )
        next_code = (
            validate_template_code(payload.code)
            if payload.code is not None
            else template.code
        )
        if payload.clear_notes:
            next_notes: str | None = None
        elif payload.notes is not None:
            next_notes = normalize_template_notes(payload.notes)
        else:
            next_notes = template.notes

        next_visibility = (
            validate_template_visibility(payload.visibility)
            if payload.visibility is not None
            else template.visibility
        )
        next_topic_tag_ids = (
            normalize_topic_tag_ids(payload.topic_tag_ids)
            if payload.topic_tag_ids is not None
            else None
        )
        if payload.free_tags is not None:
            next_free_tags, next_free_tags_text = normalize_free_tags(payload.free_tags)
        else:
            next_free_tags = None
            next_free_tags_text = None
        change_note = normalize_optional_change_note(payload.change_note)
    except TemplateValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    asset_ids = _validate_ugc_or_422(next_notes)
    if next_topic_tag_ids is not None:
        _load_valid_topic_tags(db, next_topic_tag_ids)

    now = _next_updated_at(template.updated_at, now_utc)
    content_changed = (
        next_title != template.title
        or next_language != template.language
        or next_code != template.code
        or next_notes != template.notes
    )

    prev_visibility = template.visibility
    template.title = next_title
    template.language = next_language
    template.code = next_code
    template.notes = next_notes
    template.visibility = next_visibility

    if next_visibility != prev_visibility:
        if next_visibility == "private":
            template.is_verified = False
            template.verified_by = None
            template.verified_at = None
        elif next_visibility == "org_shared":
            auto_ver = should_auto_verify(scoped.actor_user.role, next_visibility)
            template.is_verified = auto_ver
            template.verified_by = scoped.actor_user.id if auto_ver else None
            template.verified_at = now if auto_ver else None

    if next_free_tags is not None and next_free_tags_text is not None:
        template.free_tags_json = next_free_tags
        template.free_tags_text = next_free_tags_text

    if next_topic_tag_ids is not None:
        db.execute(
            delete(CodeTemplateTopicTag).where(CodeTemplateTopicTag.template_id == template.id)
        )
        for tag_id in next_topic_tag_ids:
            db.add(CodeTemplateTopicTag(template_id=template.id, tag_id=tag_id))

    if content_changed:
        template.current_revision_no = int(template.current_revision_no) + 1
        db.add(
            CodeTemplateRevision(
                org_id=template.org_id,
                template_id=template.id,
                revision_no=template.current_revision_no,
                editor_id=scoped.actor_user.id,
                title=template.title,
                language=template.language,
                code=template.code,
                notes=template.notes,
                change_note=change_note,
                created_at=now,
            )
        )

    template.updated_at = now

    if asset_ids and payload.notes is not None and not payload.clear_notes:
        attach_assets_to_target(
            db,
            public_ids=asset_ids,
            target_type="code_template",
            target_id=template.id,
            org_id=scoped.org_id,
            actor_user_id=scoped.actor_user.id,
            actor_role=scoped.actor_user.role,
            now_utc=now,
        )

    db.commit()
    db.refresh(template)
    return _build_template_detail(db, scoped, template)


def list_code_template_revisions(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    now_utc: dt.datetime,
) -> CodeTemplateRevisionListResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    template = _load_template_for_read(db, scoped, template_id, allow_deleted_for_admin=True)
    revisions = db.execute(
        select(CodeTemplateRevision)
        .where(CodeTemplateRevision.template_id == template.id)
        .order_by(CodeTemplateRevision.revision_no.desc())
    ).scalars().all()
    editor_ids = {rev.editor_id for rev in revisions}
    users_map = _load_users_map(db, editor_ids)

    return CodeTemplateRevisionListResponse(
        template_id=template.id,
        current_revision_no=int(template.current_revision_no),
        items=[
            CodeTemplateRevisionItem(
                id=rev.id,
                template_id=rev.template_id,
                revision_no=int(rev.revision_no),
                editor=_to_author_summary(users_map.get(rev.editor_id), rev.editor_id),
                title=rev.title,
                language=rev.language,
                code=rev.code,
                notes=rev.notes,
                change_note=rev.change_note,
                created_at=rev.created_at,
            )
            for rev in revisions
        ],
    )


def rollback_code_template_revision(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    revision_no: int,
    now_utc: dt.datetime,
) -> CodeTemplateDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if not can_edit_template(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        author_id=template.author_id,
    ):
        raise ApiError(403, "FORBIDDEN", "Only the template author or an admin can rollback revisions")

    target_rev = db.execute(
        select(CodeTemplateRevision).where(
            CodeTemplateRevision.template_id == template.id,
            CodeTemplateRevision.revision_no == revision_no,
        )
    ).scalar_one_or_none()
    if target_rev is None:
        raise ApiError(404, "REVISION_NOT_FOUND", "Code template revision not found")

    now = _next_updated_at(template.updated_at, now_utc)
    template.title = target_rev.title
    template.language = target_rev.language
    template.code = target_rev.code
    template.notes = target_rev.notes
    template.current_revision_no = int(template.current_revision_no) + 1
    template.updated_at = now

    db.add(
        CodeTemplateRevision(
            org_id=template.org_id,
            template_id=template.id,
            revision_no=template.current_revision_no,
            editor_id=scoped.actor_user.id,
            title=template.title,
            language=template.language,
            code=template.code,
            notes=template.notes,
            change_note=f"Rollback to r{revision_no}",
            created_at=now,
        )
    )

    db.commit()
    db.refresh(template)
    return _build_template_detail(db, scoped, template)


def set_code_template_verified(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    verified: bool,
    reason: str | None,
    now_utc: dt.datetime,
) -> CodeTemplateDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)
    if not is_teacher_or_above(scoped.actor_user.role):
        raise ApiError(403, "FORBIDDEN", "Teacher or admin role required to verify templates")

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if template.visibility != "org_shared":
        raise ApiError(
            422,
            "CANNOT_VERIFY_PRIVATE_TEMPLATE",
            "Only Org Shared templates can be verified or unverified",
        )

    try:
        clean_reason = normalize_optional_reason(reason)
    except TemplateValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(template.updated_at, now_utc)
    previous_verified = bool(template.is_verified)
    template.is_verified = verified
    template.verified_by = scoped.actor_user.id if verified else None
    template.verified_at = now if verified else None
    template.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="verify_template" if verified else "unverify_template",
        target_type="code_template",
        target_id=template.id,
        reason=clean_reason,
        metadata={
            "previous_is_verified": previous_verified,
            "author_id": template.author_id,
            "visibility": template.visibility,
        },
        created_at=now,
    )

    db.commit()
    db.refresh(template)
    return _build_template_detail(db, scoped, template)


def demote_code_template_private(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    reason: str,
    now_utc: dt.datetime,
) -> CodeTemplateDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)
    if not is_teacher_or_above(scoped.actor_user.role):
        raise ApiError(403, "FORBIDDEN", "Teacher or admin role required to demote templates")

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if template.visibility != "org_shared":
        raise ApiError(422, "ALREADY_PRIVATE", "Code template is already private")

    try:
        clean_reason = normalize_required_reason(reason)
    except TemplateValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(template.updated_at, now_utc)
    previous_verified = bool(template.is_verified)
    template.visibility = "private"
    template.is_verified = False
    template.verified_by = None
    template.verified_at = None
    template.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="demote_template_private",
        target_type="code_template",
        target_id=template.id,
        reason=clean_reason,
        metadata={
            "author_id": template.author_id,
            "previous_visibility": "org_shared",
            "previous_is_verified": previous_verified,
        },
        created_at=now,
    )

    db.commit()
    db.refresh(template)
    return _build_template_detail(db, scoped, template)


def soft_delete_code_template(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    reason: str | None,
    now_utc: dt.datetime,
) -> dict[str, Any]:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        for_update=True,
        allow_deleted_for_admin=False,
    )
    if not can_delete_template(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        author_id=template.author_id,
    ):
        raise ApiError(403, "FORBIDDEN", "Only the template author or an admin can delete this template")

    try:
        clean_reason = normalize_optional_reason(reason)
    except TemplateValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(template.updated_at, now_utc)
    template.deleted_at = now
    template.deleted_by = scoped.actor_user.id
    template.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="delete_template",
        target_type="code_template",
        target_id=template.id,
        reason=clean_reason,
        metadata={
            "author_id": template.author_id,
            "visibility": template.visibility,
        },
        created_at=now,
    )

    db.commit()
    return {"id": template.id, "deleted_at": now}


def restore_code_template(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    reason: str | None,
    now_utc: dt.datetime,
) -> CodeTemplateDetailResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)
    if not is_admin_role(scoped.actor_user.role):
        raise ApiError(403, "FORBIDDEN", "Only Org Admin or Super Admin can restore templates")

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        for_update=True,
        allow_deleted_for_admin=True,
    )
    if template.deleted_at is None:
        raise ApiError(409, "TEMPLATE_NOT_DELETED", "Code template is not deleted")

    try:
        clean_reason = normalize_optional_reason(reason)
    except TemplateValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = _next_updated_at(template.updated_at, now_utc)
    previous_deleted_by = template.deleted_by
    template.deleted_at = None
    template.deleted_by = None
    template.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="restore_template",
        target_type="code_template",
        target_id=template.id,
        reason=clean_reason,
        metadata={
            "author_id": template.author_id,
            "previous_deleted_by": previous_deleted_by,
        },
        created_at=now,
    )

    db.commit()
    db.refresh(template)
    return _build_template_detail(db, scoped, template)


def toggle_code_template_upvote(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    upvote: bool,
    now_utc: dt.datetime,
) -> UpvoteStateResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        allow_deleted_for_admin=False,
    )
    now = normalize_utc_naive(now_utc)
    upvoted, count = toggle_content_upvote(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="code_template",
        target_id=template.id,
        upvote=upvote,
        now_utc=now,
    )
    db.commit()
    return UpvoteStateResponse(
        target_type="code_template",
        target_id=template.id,
        upvoted=upvoted,
        upvote_count=count,
    )


def list_template_comments(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    now_utc: dt.datetime,
) -> TemplateCommentListResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    template = _load_template_for_read(db, scoped, template_id, allow_deleted_for_admin=True)

    rows = db.execute(
        select(TemplateComment)
        .where(
            TemplateComment.template_id == template.id,
            TemplateComment.org_id == scoped.org_id,
        )
        .order_by(TemplateComment.created_at.asc(), TemplateComment.id.asc())
    ).scalars().all()

    admin = is_admin_role(scoped.actor_user.role)
    actor_id = scoped.actor_user.id
    actor_role = scoped.actor_user.role

    user_ids: set[int] = set()
    comment_ids: list[int] = []
    roots: list[TemplateComment] = []
    replies_by_root: dict[int, list[TemplateComment]] = defaultdict(list)

    for cmt in rows:
        comment_ids.append(cmt.id)
        user_ids.add(cmt.author_id)
        if cmt.reply_to_user_id is not None:
            user_ids.add(cmt.reply_to_user_id)
        if cmt.root_comment_id is None:
            roots.append(cmt)
        else:
            replies_by_root[int(cmt.root_comment_id)].append(cmt)

    users_map = _load_users_map(db, user_ids)
    upvoted_ids = get_user_upvoted_target_ids(
        db,
        org_id=scoped.org_id,
        user_id=actor_id,
        target_type="template_comment",
        target_ids=comment_ids,
    )

    total_active_count = sum(1 for cmt in rows if cmt.deleted_at is None)
    items: list[TemplateCommentItem] = []

    for root in roots:
        raw_children = replies_by_root.get(root.id, [])
        visible_replies: list[TemplateCommentReplyItem] = []
        has_live_child = False

        for child in raw_children:
            child_deleted = child.deleted_at is not None
            if not child_deleted:
                has_live_child = True
            if child_deleted and not admin:
                continue
            reply_to_summary = (
                _to_author_summary(users_map.get(child.reply_to_user_id), child.reply_to_user_id)
                if child.reply_to_user_id is not None
                else None
            )
            visible_replies.append(
                TemplateCommentReplyItem(
                    id=child.id,
                    template_id=child.template_id,
                    root_comment_id=root.id,
                    author=_to_author_summary(users_map.get(child.author_id), child.author_id),
                    reply_to_user=reply_to_summary,
                    content=DELETED_COMMENT_TOMBSTONE if child_deleted else child.content,
                    upvote_count=int(child.upvote_count),
                    my_upvoted=(not child_deleted) and (child.id in upvoted_ids),
                    is_deleted=child_deleted,
                    deleted_at=child.deleted_at,
                    created_at=child.created_at,
                    updated_at=child.updated_at,
                    can_delete=(not child_deleted)
                    and can_delete_comment(
                        actor_user_id=actor_id,
                        actor_role=actor_role,
                        author_id=child.author_id,
                    ),
                    can_restore=child_deleted and admin,
                )
            )

        root_deleted = root.deleted_at is not None
        if root_deleted and not has_live_child and not admin:
            continue

        items.append(
            TemplateCommentItem(
                id=root.id,
                template_id=root.template_id,
                root_comment_id=None,
                author=_to_author_summary(users_map.get(root.author_id), root.author_id),
                content=DELETED_COMMENT_TOMBSTONE if root_deleted else root.content,
                upvote_count=int(root.upvote_count),
                my_upvoted=(not root_deleted) and (root.id in upvoted_ids),
                is_deleted=root_deleted,
                deleted_at=root.deleted_at,
                created_at=root.created_at,
                updated_at=root.updated_at,
                can_delete=(not root_deleted)
                and can_delete_comment(
                    actor_user_id=actor_id,
                    actor_role=actor_role,
                    author_id=root.author_id,
                ),
                can_restore=root_deleted and admin,
                replies=visible_replies,
            )
        )

    return TemplateCommentListResponse(
        template_id=template.id,
        total_active_count=total_active_count,
        items=items,
    )


def create_template_comment(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    payload: CreateTemplateCommentRequest,
    now_utc: dt.datetime,
) -> TemplateCommentItem:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    try:
        content = normalize_comment_content(payload.content)
    except TemplateValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    asset_ids = _validate_ugc_or_422(content)
    assert_org_active_for_execution(
        db,
        scoped.org_id,
        lock_share=not bool(asset_ids),
        lock_update=bool(asset_ids),
    )

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        allow_deleted_for_admin=False,
    )

    root_comment_id: int | None = None
    reply_to_user_id: int | None = None
    if payload.parent_comment_id is not None:
        parent = db.get(TemplateComment, payload.parent_comment_id)
        if (
            parent is None
            or parent.org_id != scoped.org_id
            or parent.template_id != template.id
            or parent.deleted_at is not None
        ):
            raise ApiError(404, "COMMENT_NOT_FOUND", "Parent template comment not found")
        if parent.root_comment_id is None:
            root_comment_id = parent.id
        else:
            root_comment_id = int(parent.root_comment_id)
        reply_to_user_id = parent.author_id

    now = normalize_utc_naive(now_utc)
    comment = TemplateComment(
        org_id=scoped.org_id,
        template_id=template.id,
        author_id=scoped.actor_user.id,
        root_comment_id=root_comment_id,
        reply_to_user_id=reply_to_user_id,
        content=content,
        upvote_count=0,
        created_at=now,
        updated_at=now,
    )
    db.add(comment)
    db.flush()

    if asset_ids:
        attach_assets_to_target(
            db,
            public_ids=asset_ids,
            target_type="template_comment",
            target_id=comment.id,
            org_id=scoped.org_id,
            actor_user_id=scoped.actor_user.id,
            actor_role=scoped.actor_user.role,
            now_utc=now,
        )

    db.commit()
    db.refresh(comment)

    author_row = db.get(User, comment.author_id)
    reply_to_row = (
        db.get(User, comment.reply_to_user_id) if comment.reply_to_user_id is not None else None
    )
    return TemplateCommentItem(
        id=comment.id,
        template_id=comment.template_id,
        root_comment_id=comment.root_comment_id,
        author=_to_author_summary(author_row, comment.author_id),
        reply_to_user=(
            _to_author_summary(reply_to_row, comment.reply_to_user_id)
            if comment.reply_to_user_id is not None
            else None
        ),
        content=comment.content,
        upvote_count=0,
        my_upvoted=False,
        is_deleted=False,
        deleted_at=None,
        created_at=comment.created_at,
        updated_at=comment.updated_at,
        can_delete=True,
        can_restore=False,
        replies=[],
    )


def soft_delete_template_comment(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    comment_id: int,
    reason: str | None,
    now_utc: dt.datetime,
) -> dict[str, Any]:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        allow_deleted_for_admin=False,
    )
    comment = db.get(TemplateComment, comment_id)
    if (
        comment is None
        or comment.org_id != scoped.org_id
        or comment.template_id != template.id
        or comment.deleted_at is not None
    ):
        raise ApiError(404, "COMMENT_NOT_FOUND", "Template comment not found")

    if not can_delete_comment(
        actor_user_id=scoped.actor_user.id,
        actor_role=scoped.actor_user.role,
        author_id=comment.author_id,
    ):
        raise ApiError(403, "FORBIDDEN", "Insufficient permissions to delete this comment")

    try:
        clean_reason = normalize_optional_reason(reason)
    except TemplateValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = normalize_utc_naive(now_utc)
    comment.deleted_at = now
    comment.deleted_by = scoped.actor_user.id
    comment.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="delete_template_comment",
        target_type="template_comment",
        target_id=comment.id,
        reason=clean_reason,
        metadata={
            "template_id": template.id,
            "author_id": comment.author_id,
            "root_comment_id": comment.root_comment_id,
        },
        created_at=now,
    )

    db.commit()
    return {"id": comment.id, "template_id": template.id, "deleted_at": now}


def restore_template_comment(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    comment_id: int,
    reason: str | None,
    now_utc: dt.datetime,
) -> TemplateCommentItem:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)
    if not is_admin_role(scoped.actor_user.role):
        raise ApiError(403, "FORBIDDEN", "Only Org Admin or Super Admin can restore template comments")

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        allow_deleted_for_admin=True,
    )
    comment = db.get(TemplateComment, comment_id)
    if (
        comment is None
        or comment.org_id != scoped.org_id
        or comment.template_id != template.id
    ):
        raise ApiError(404, "COMMENT_NOT_FOUND", "Template comment not found")
    if comment.deleted_at is None:
        raise ApiError(409, "COMMENT_NOT_DELETED", "Template comment is not deleted")

    try:
        clean_reason = normalize_optional_reason(reason)
    except TemplateValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    now = normalize_utc_naive(now_utc)
    previous_deleted_by = comment.deleted_by
    comment.deleted_at = None
    comment.deleted_by = None
    comment.updated_at = now

    record_moderation_log(
        db,
        org_id=scoped.org_id,
        actor_user_id=scoped.actor_user.id,
        action="restore_template_comment",
        target_type="template_comment",
        target_id=comment.id,
        reason=clean_reason,
        metadata={
            "template_id": template.id,
            "author_id": comment.author_id,
            "previous_deleted_by": previous_deleted_by,
        },
        created_at=now,
    )

    db.commit()
    db.refresh(comment)
    author_row = db.get(User, comment.author_id)
    reply_to_row = (
        db.get(User, comment.reply_to_user_id) if comment.reply_to_user_id is not None else None
    )
    return TemplateCommentItem(
        id=comment.id,
        template_id=comment.template_id,
        root_comment_id=comment.root_comment_id,
        author=_to_author_summary(author_row, comment.author_id),
        reply_to_user=(
            _to_author_summary(reply_to_row, comment.reply_to_user_id)
            if comment.reply_to_user_id is not None
            else None
        ),
        content=comment.content,
        upvote_count=int(comment.upvote_count),
        my_upvoted=False,
        is_deleted=False,
        deleted_at=None,
        created_at=comment.created_at,
        updated_at=comment.updated_at,
        can_delete=True,
        can_restore=False,
        replies=[],
    )


def toggle_template_comment_upvote(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    template_id: int,
    comment_id: int,
    upvote: bool,
    now_utc: dt.datetime,
) -> UpvoteStateResponse:
    enforce_not_in_exam_mode(db, scoped.auth, now_utc=now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)

    template = _load_template_for_read(
        db,
        scoped,
        template_id,
        allow_deleted_for_admin=False,
    )
    comment = db.get(TemplateComment, comment_id)
    if (
        comment is None
        or comment.org_id != scoped.org_id
        or comment.template_id != template.id
        or comment.deleted_at is not None
    ):
        raise ApiError(404, "COMMENT_NOT_FOUND", "Template comment not found")

    now = normalize_utc_naive(now_utc)
    upvoted, count = toggle_content_upvote(
        db,
        org_id=scoped.org_id,
        user_id=scoped.actor_user.id,
        target_type="template_comment",
        target_id=comment.id,
        upvote=upvote,
        now_utc=now,
    )
    db.commit()
    return UpvoteStateResponse(
        target_type="template_comment",
        target_id=comment.id,
        upvoted=upvoted,
        upvote_count=count,
    )
