from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import stat
import uuid
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from sqlalchemy import and_, case, delete, exists, func, inspect as sa_inspect, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings

from app.models.org_user import Organization, utc_now
from app.models.problem import (
    MediaAsset,
    Problem,
    ProblemStatement,
    ProblemTopicTag,
    TestBundle,
    TopicTag,
)
from app.models.submission import UserProblemStatus
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext, Role
from app.modules.governance import seams as governance_seams
from app.modules.orgs.quotas import enforce_and_charge_org_storage, lock_organization
from app.modules.problems.limits import compute_all_effective_limits
from app.modules.problems.markdown_validation import (
    build_ngram_boolean_query,
    escape_like_pattern,
    extract_asset_public_ids,
    parse_external_search_query,
)
from app.modules.problems.schemas import (
    EffectiveLimitResponse,
    LanguageLimitOverridePayload,
    ProblemCreateRequest,
    ProblemDetailResponse,
    ProblemListItemResponse,
    ProblemListResponse,
    ProblemSamplePayload,
    ProblemStatementPayload,
    ProblemStatementResponse,
    ProblemUpdateRequest,
    TestBundleSummary,
    TopicTagCreateRequest,
    TopicTagSummary,
    TopicTagUpdateRequest,
    TranslationSource,
    UserProblemStatusValue,
)


def topic_tag_to_summary(tag: TopicTag) -> TopicTagSummary:
    return TopicTagSummary(
        id=tag.id,
        parent_id=tag.parent_id,
        slug=tag.slug,
        name=tag.name,
        aliases=list(tag.aliases_json or []),
        sort_order=tag.sort_order,
    )


def list_topic_tags(db: Session) -> list[TopicTagSummary]:
    rows = (
        db.execute(
            select(TopicTag).order_by(
                TopicTag.parent_id.is_not(None),
                TopicTag.sort_order.asc(),
                TopicTag.id.asc(),
            )
        )
        .scalars()
        .all()
    )
    return [topic_tag_to_summary(row) for row in rows]


def create_topic_tag(db: Session, payload: TopicTagCreateRequest) -> TopicTagSummary:
    if payload.parent_id is not None:
        parent = db.get(TopicTag, payload.parent_id)
        if parent is None:
            raise ApiError(404, "TOPIC_TAG_NOT_FOUND", "Parent topic tag not found")
        if parent.parent_id is not None:
            raise ApiError(
                422,
                "TOPIC_TAG_MAX_DEPTH",
                "Topic tags support at most two levels (category -> algorithm tag)",
            )

    tag = TopicTag(
        parent_id=payload.parent_id,
        slug=payload.slug,
        name=payload.name,
        aliases_json=list(payload.aliases),
        sort_order=payload.sort_order,
    )
    db.add(tag)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "TOPIC_TAG_SLUG_CONFLICT",
            f"Topic tag slug '{payload.slug}' already exists",
        ) from exc
    db.refresh(tag)
    return topic_tag_to_summary(tag)


def update_topic_tag(
    db: Session,
    tag_id: int,
    payload: TopicTagUpdateRequest,
) -> TopicTagSummary:
    tag = db.get(TopicTag, tag_id)
    if tag is None:
        raise ApiError(404, "TOPIC_TAG_NOT_FOUND", "Topic tag not found")

    if "parent_id" in payload.model_fields_set:
        new_parent_id = payload.parent_id
        if new_parent_id == tag.id:
            raise ApiError(422, "TOPIC_TAG_INVALID_PARENT", "Topic tag cannot be its own parent")
        if new_parent_id is not None:
            has_children = db.execute(
                select(func.count(TopicTag.id)).where(TopicTag.parent_id == tag.id)
            ).scalar_one()
            if has_children > 0:
                raise ApiError(
                    422,
                    "TOPIC_TAG_MAX_DEPTH",
                    "Category with child tags cannot be nested under another category",
                )
            parent = db.get(TopicTag, new_parent_id)
            if parent is None:
                raise ApiError(404, "TOPIC_TAG_NOT_FOUND", "Parent topic tag not found")
            if parent.parent_id is not None:
                raise ApiError(
                    422,
                    "TOPIC_TAG_MAX_DEPTH",
                    "Topic tags support at most two levels (category -> algorithm tag)",
                )
        tag.parent_id = new_parent_id

    if payload.slug is not None:
        tag.slug = payload.slug
    if payload.name is not None:
        tag.name = payload.name
    if payload.aliases is not None:
        tag.aliases_json = list(payload.aliases)
    if payload.sort_order is not None:
        tag.sort_order = payload.sort_order

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "TOPIC_TAG_SLUG_CONFLICT",
            f"Topic tag slug '{tag.slug}' already exists",
        ) from exc
    db.refresh(tag)
    return topic_tag_to_summary(tag)


def delete_topic_tag(db: Session, tag_id: int) -> None:
    tag = db.get(TopicTag, tag_id)
    if tag is None:
        raise ApiError(404, "TOPIC_TAG_NOT_FOUND", "Topic tag not found")

    child_count = db.execute(
        select(func.count(TopicTag.id)).where(TopicTag.parent_id == tag.id)
    ).scalar_one()
    if child_count > 0:
        raise ApiError(
            409,
            "TOPIC_TAG_HAS_CHILDREN",
            "Cannot delete category tag while child tags still reference it",
        )

    db.delete(tag)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "TOPIC_TAG_IN_USE",
            "Topic tag cannot be deleted while referenced",
        ) from exc


REDACTED_PROBLEM_TITLE = "Private Problem"


def resolve_submission_problem_title(
    raw_title: str,
    *,
    can_view_statement: bool,
) -> str:
    if not can_view_statement:
        return REDACTED_PROBLEM_TITLE
    return raw_title


def can_view_problem(ctx: AuthContext, problem: Problem) -> bool:
    if ctx.is_super_admin:
        if (
            ctx.is_acting_org
            and problem.visibility != "platform_public"
            and problem.origin_org_id != ctx.effective_org_id
        ):
            return False
        return True

    role = ctx.actor_user.role
    if role == Role.STUDENT:
        if problem.status != "published":
            return False
        if problem.visibility == "platform_public":
            return True
        return (
            problem.visibility == "org_only"
            and problem.origin_org_id is not None
            and problem.origin_org_id == ctx.effective_org_id
        )

    if problem.visibility == "platform_public":
        return problem.status == "published"

    if problem.origin_org_id is None or problem.origin_org_id != ctx.effective_org_id:
        return False

    if problem.visibility == "org_only":
        return True

    if role == Role.ORG_ADMIN:
        return True
    return problem.created_by == ctx.actor_user.id


def can_edit_problem(
    ctx: AuthContext,
    problem: Problem,
    *,
    require_org_id: int | None = None,
) -> bool:
    if require_org_id is not None:
        if problem.origin_org_id != require_org_id:
            return False
        if problem.visibility == "platform_public":
            return False

    if ctx.is_super_admin:
        if (
            ctx.is_acting_org
            and problem.visibility != "platform_public"
            and problem.origin_org_id != ctx.effective_org_id
        ):
            return False
        return True

    role = ctx.actor_user.role
    if role == Role.STUDENT:
        return False

    if problem.visibility == "platform_public":
        return False

    if problem.origin_org_id is None or problem.origin_org_id != ctx.effective_org_id:
        return False

    if role == Role.ORG_ADMIN:
        return True
    if problem.visibility == "org_only":
        return True
    return problem.created_by == ctx.actor_user.id


def find_problem_by_id_or_code(
    db: Session,
    id_or_code: str,
    *,
    populate_existing: bool = False,
) -> Problem | None:
    raw = id_or_code.strip()
    if not raw:
        return None
    stmt = (
        select(Problem)
        .options(
            selectinload(Problem.statements),
            selectinload(Problem.tag_links).selectinload(ProblemTopicTag.tag),
            selectinload(Problem.active_test_bundle).selectinload(TestBundle.verifier),
        )
    )
    if populate_existing:
        stmt = stmt.execution_options(populate_existing=True)
    if raw.isdigit():
        stmt = stmt.where(Problem.id == int(raw))
    else:
        stmt = stmt.where(Problem.problem_code == raw.upper())
    return db.execute(stmt).scalar_one_or_none()


def _reload_problem_fresh(db: Session, problem: Problem) -> Problem:
    problem_id = problem.id
    db.expire(problem)
    reloaded = find_problem_by_id_or_code(db, str(problem_id), populate_existing=True)
    assert reloaded is not None
    return reloaded


def get_visible_problem_or_404(
    db: Session,
    ctx: AuthContext,
    id_or_code: str,
) -> Problem:
    problem = find_problem_by_id_or_code(db, id_or_code)
    if problem is None or not can_view_problem(ctx, problem):
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")
    return problem


def assert_problem_editable_or_404(
    ctx: AuthContext,
    problem: Problem,
    *,
    require_org_id: int | None = None,
) -> None:
    if (
        problem.visibility == "platform_public"
        and not ctx.is_super_admin
        and (require_org_id is None or problem.origin_org_id == require_org_id)
    ):
        raise ApiError(
            403,
            "PROBLEM_STEWARDSHIP_LOCKED",
            "Only Super Admin may modify platform_public problems",
        )

    if not can_edit_problem(ctx, problem, require_org_id=require_org_id):
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")


def get_editable_problem_or_404(
    db: Session,
    ctx: AuthContext,
    id_or_code: str,
    *,
    require_org_id: int | None = None,
) -> Problem:
    problem = find_problem_by_id_or_code(db, id_or_code)
    if problem is None:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")
    assert_problem_editable_or_404(ctx, problem, require_org_id=require_org_id)
    return problem


def _collect_markdown_texts(statements: Sequence[ProblemStatementPayload]) -> list[str]:
    texts: list[str] = []
    for stmt in statements:
        texts.append(stmt.description_md)
        texts.append(stmt.input_format_md)
        texts.append(stmt.output_format_md)
        texts.append(stmt.constraints_and_hints_md)
        for sample in stmt.samples:
            if sample.explanation:
                texts.append(sample.explanation)
    return texts


def attach_problem_assets(
    db: Session,
    *,
    problem: Problem,
    actor_user_id: int,
    actor_role: Role,
    markdown_texts: Sequence[str],
) -> list[MediaAsset]:
    public_ids = extract_asset_public_ids(markdown_texts)
    if not public_ids:
        return []

    query = (
        select(MediaAsset)
        .where(
            MediaAsset.public_id.in_(public_ids),
            MediaAsset.status != "deleted",
        )
        .order_by(MediaAsset.id.asc())
    )
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "mysql":
        query = query.with_for_update()

    assets = db.execute(query).scalars().all()
    by_public_id = {asset.public_id.lower(): asset for asset in assets}

    if len(by_public_id) != len(public_ids):
        raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

    org_storage_deltas: dict[int, int] = defaultdict(int)
    pending_to_attach: list[MediaAsset] = []
    now = utc_now()

    for public_id in public_ids:
        asset = by_public_id[public_id]
        if asset.status == "attached":
            if asset.problem_id == problem.id:
                continue
            if actor_role != Role.SUPER_ADMIN and asset.org_id != problem.origin_org_id:
                raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")
            raise ApiError(
                409,
                "ASSET_ALREADY_ATTACHED",
                "Media asset is already attached to another problem",
            )
        if (
            asset.status != "pending"
            or asset.problem_id is not None
            or asset.attached_target_type is not None
        ):
            raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

        if problem.origin_org_id is not None:
            if asset.org_id != problem.origin_org_id:
                if not (
                    actor_role == Role.SUPER_ADMIN
                    and problem.visibility == "platform_public"
                    and asset.org_id is None
                ):
                    raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")
        else:
            if asset.org_id is not None:
                raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

        if actor_role == Role.TEACHER and asset.uploaded_by != actor_user_id:
            raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

        pending_to_attach.append(asset)

    if pending_to_attach:
        pending_ids = [asset.id for asset in pending_to_attach]
        claim = db.execute(
            update(MediaAsset)
            .where(
                MediaAsset.id.in_(pending_ids),
                MediaAsset.status == "pending",
                MediaAsset.problem_id.is_(None),
                MediaAsset.attached_target_type.is_(None),
            )
            .values(
                status="attached",
                problem_id=problem.id,
                attached_target_type="problem",
                attached_target_id=problem.id,
                attached_at=now,
            )
        )
        if claim.rowcount != len(pending_ids):
            raise ApiError(404, "ASSET_NOT_FOUND", "Referenced media asset not found")

        for asset in pending_to_attach:
            if asset.org_id is not None:
                org_storage_deltas[asset.org_id] += asset.size_bytes

    for org_id, delta_bytes in org_storage_deltas.items():
        if delta_bytes > 0:
            enforce_and_charge_org_storage(
                db,
                org_id=org_id,
                delta_bytes=delta_bytes,
                charge=True,
            )

    return pending_to_attach


def _validate_and_resolve_tag_ids(db: Session, tag_ids: Sequence[int]) -> list[int]:
    deduped = list(dict.fromkeys(tag_ids))
    if not deduped:
        return []
    existing_ids = set(
        db.execute(select(TopicTag.id).where(TopicTag.id.in_(deduped))).scalars().all()
    )
    missing = [tid for tid in deduped if tid not in existing_ids]
    if missing:
        raise ApiError(
            422,
            "INVALID_TOPIC_TAG",
            f"Unknown topic tag IDs: {', '.join(str(x) for x in missing)}",
        )
    return deduped


def _serialize_overrides(
    overrides: dict[str, LanguageLimitOverridePayload] | None,
) -> dict[str, dict[str, int]] | None:
    if not overrides:
        return None
    out: dict[str, dict[str, int]] = {}
    for lang, cfg in overrides.items():
        entry: dict[str, int] = {}
        if cfg.time_limit_ms is not None:
            entry["time_limit_ms"] = cfg.time_limit_ms
        if cfg.memory_limit_kb is not None:
            entry["memory_limit_kb"] = cfg.memory_limit_kb
        if entry:
            out[lang] = entry
    return out or None


def _serialize_samples(samples: Sequence[ProblemSamplePayload]) -> list[dict[str, Any]]:
    return [
        {
            "input": sample.input,
            "output": sample.output,
            **({"explanation": sample.explanation} if sample.explanation else {}),
        }
        for sample in samples
    ]


def _replace_problem_statements(
    db: Session,
    problem: Problem,
    statements: Sequence[ProblemStatementPayload],
    *,
    actor_user_id: int | None = None,
) -> None:
    existing_rows = (
        db.execute(
            select(ProblemStatement)
            .where(ProblemStatement.problem_id == problem.id)
            .order_by(ProblemStatement.id.asc())
        )
        .scalars()
        .all()
    )
    existing_by_lang = {stmt.lang: stmt for stmt in existing_rows}
    had_existing = bool(existing_rows)
    incoming_langs = {stmt.lang for stmt in statements}

    for lang, existing in existing_by_lang.items():
        if lang not in incoming_langs:
            db.delete(existing)
    db.flush()

    explicit_original_lang = next(
        (payload.lang for payload in statements if payload.is_original is True),
        None,
    )
    preserved_original_lang = (
        next(
            (
                stmt.lang
                for stmt in existing_rows
                if stmt.is_original and stmt.lang in incoming_langs
            ),
            None,
        )
        if explicit_original_lang is None
        else None
    )
    resolved_original_lang = explicit_original_lang or preserved_original_lang or statements[0].lang

    for payload in statements:
        samples_data = _serialize_samples(payload.samples)
        is_orig = payload.lang == resolved_original_lang
        existing = existing_by_lang.get(payload.lang)
        if existing is not None:
            content_changed = (
                existing.title != payload.title
                or existing.description_md != payload.description_md
                or existing.input_format_md != payload.input_format_md
                or existing.output_format_md != payload.output_format_md
                or existing.constraints_and_hints_md != payload.constraints_and_hints_md
                or (existing.samples_json or []) != samples_data
            )
            existing.title = payload.title
            existing.description_md = payload.description_md
            existing.input_format_md = payload.input_format_md
            existing.output_format_md = payload.output_format_md
            existing.constraints_and_hints_md = payload.constraints_and_hints_md
            existing.samples_json = samples_data
            existing.is_original = is_orig
            if is_orig:
                existing.is_stale = False
            else:
                existing.is_stale = False
                if content_changed or payload.translation_source is None or payload.translation_source == "manual":
                    existing.translation_source = "manual"
                    if actor_user_id is not None:
                        existing.translated_by = actor_user_id
                else:
                    existing.translation_source = payload.translation_source
        else:
            translation_source = (
                None
                if is_orig
                else (
                    payload.translation_source
                    if payload.translation_source is not None
                    else ("manual" if had_existing else None)
                )
            )
            translated_by = (
                None
                if is_orig or translation_source is None
                else actor_user_id
            )
            db.add(
                ProblemStatement(
                    problem_id=problem.id,
                    lang=payload.lang,
                    is_original=is_orig,
                    is_stale=False,
                    translation_source=translation_source,
                    translated_by=translated_by,
                    title=payload.title,
                    description_md=payload.description_md,
                    input_format_md=payload.input_format_md,
                    output_format_md=payload.output_format_md,
                    constraints_and_hints_md=payload.constraints_and_hints_md,
                    samples_json=samples_data,
                )
            )


def apply_import_statement_update(
    db: Session,
    *,
    ctx: AuthContext,
    problem: Problem,
    statements: Sequence[ProblemStatementPayload],
    source_metadata: dict[str, Any],
    commit: bool = False,
) -> tuple[Problem, bool]:
    existing_rows = (
        db.execute(
            select(ProblemStatement)
            .where(ProblemStatement.problem_id == problem.id)
            .order_by(ProblemStatement.id.asc())
        )
        .scalars()
        .all()
    )
    orig_stmt = next((s for s in existing_rows if s.is_original), None)
    if orig_stmt is None and existing_rows:
        orig_stmt = existing_rows[0]
        orig_stmt.is_original = True

    incoming_orig = next(
        (stmt for stmt in statements if stmt.is_original is True),
        statements[0],
    )

    written_payloads: list[ProblemStatementPayload] = [incoming_orig]
    translation_stale = False

    if orig_stmt is None:
        db.add(
            ProblemStatement(
                problem_id=problem.id,
                lang=incoming_orig.lang,
                is_original=True,
                is_stale=False,
                translation_source=None,
                translated_by=None,
                title=incoming_orig.title,
                description_md=incoming_orig.description_md,
                input_format_md=incoming_orig.input_format_md,
                output_format_md=incoming_orig.output_format_md,
                constraints_and_hints_md=incoming_orig.constraints_and_hints_md,
                samples_json=_serialize_samples(incoming_orig.samples),
            )
        )
    else:
        previous_orig_lang = orig_stmt.lang
        existing_non_orig = [row for row in existing_rows if row.id != orig_stmt.id]
        if incoming_orig.lang != previous_orig_lang and any(
            row.lang == incoming_orig.lang for row in existing_non_orig
        ):
            raise ApiError(
                409,
                "STATEMENT_LANGUAGE_CONFLICT",
                f"Cannot change original statement language to {incoming_orig.lang!r} while a translation row with that language exists",
            )
        orig_stmt.lang = incoming_orig.lang
        orig_stmt.is_original = True
        orig_stmt.is_stale = False
        orig_stmt.title = incoming_orig.title
        orig_stmt.description_md = incoming_orig.description_md
        orig_stmt.input_format_md = incoming_orig.input_format_md
        orig_stmt.output_format_md = incoming_orig.output_format_md
        orig_stmt.constraints_and_hints_md = incoming_orig.constraints_and_hints_md
        orig_stmt.samples_json = _serialize_samples(incoming_orig.samples)

        for translation_row in existing_non_orig:
            translation_row.is_stale = True
            if translation_row.lang == "zh" or orig_stmt.lang != "zh":
                translation_stale = True

        existing_langs = {orig_stmt.lang, *(row.lang for row in existing_non_orig)}
        if previous_orig_lang == "zh" and not existing_non_orig:
            for extra in statements:
                if extra is incoming_orig or extra.lang in existing_langs:
                    continue
                db.add(
                    ProblemStatement(
                        problem_id=problem.id,
                        lang=extra.lang,
                        is_original=False,
                        is_stale=False,
                        translation_source=extra.translation_source,
                        translated_by=None,
                        title=extra.title,
                        description_md=extra.description_md,
                        input_format_md=extra.input_format_md,
                        output_format_md=extra.output_format_md,
                        constraints_and_hints_md=extra.constraints_and_hints_md,
                        samples_json=_serialize_samples(extra.samples),
                    )
                )
                existing_langs.add(extra.lang)
                written_payloads.append(extra)

    for field in ("source_url", "source_difficulty", "contest_series", "contest_year"):
        if field in source_metadata:
            setattr(problem, field, source_metadata[field])

    try:
        db.flush()
        attach_problem_assets(
            db,
            problem=problem,
            actor_user_id=ctx.actor_user.id,
            actor_role=ctx.actor_user.role,
            markdown_texts=_collect_markdown_texts(written_payloads),
        )
        if commit:
            db.commit()
        else:
            db.flush()
    except IntegrityError as exc:
        if commit:
            db.rollback()
        raise ApiError(
            409,
            "PROBLEM_DUPLICATE_EXTERNAL_ID",
            "A problem with the same source_platform and external_id already exists in this scope",
        ) from exc
    except ApiError:
        if commit:
            db.rollback()
        raise

    return _reload_problem_fresh(db, problem), translation_stale


def _replace_problem_tags(db: Session, problem_id: int, tag_ids: Sequence[int]) -> None:
    db.execute(delete(ProblemTopicTag).where(ProblemTopicTag.problem_id == problem_id))
    for tag_id in tag_ids:
        db.add(ProblemTopicTag(problem_id=problem_id, tag_id=tag_id))


def create_or_update_problem(
    db: Session,
    *,
    ctx: AuthContext,
    payload: ProblemCreateRequest | ProblemUpdateRequest,
    problem: Problem | None = None,
    origin_org_id: int | None = None,
    commit: bool = True,
    testcases_dir: str | Path | None = None,
    now_utc: dt.datetime | None = None,
) -> Problem:
    if problem is None:
        if not isinstance(payload, ProblemCreateRequest):
            raise TypeError("ProblemCreateRequest required when creating a problem")

        if payload.visibility == "platform_public" and not ctx.is_super_admin:
            raise ApiError(
                403,
                "FORBIDDEN",
                "Only Super Admin may create platform_public problems",
            )

        resolved_org_id: int | None
        if payload.visibility == "platform_public":
            resolved_org_id = origin_org_id
        else:
            resolved_org_id = (
                origin_org_id if origin_org_id is not None else ctx.effective_org_id
            )
            if resolved_org_id is None:
                raise ApiError(
                    400,
                    "ACTING_ORG_REQUIRED",
                    "Organization scope is required for non-public problems",
                )

        initial_status = payload.status or "draft"
        if initial_status == "published":
            raise ApiError(
                422,
                "TEST_BUNDLE_REQUIRED",
                "A problem cannot be published without a bound test bundle",
            )

        resolved_tags = _validate_and_resolve_tag_ids(db, payload.tag_ids)

        problem = Problem(
            problem_code=f"__tmp_{uuid.uuid4().hex[:24]}",
            visibility=payload.visibility,
            status=initial_status,
            origin_org_id=resolved_org_id,
            created_by=ctx.actor_user.id,
            source_platform=payload.source_platform,
            external_id=payload.external_id,
            source_url=payload.source_url,
            source_difficulty=payload.source_difficulty,
            difficulty=payload.difficulty,
            contest_series=payload.contest_series,
            contest_year=payload.contest_year,
            time_limit_ms=payload.time_limit_ms,
            memory_limit_kb=payload.memory_limit_kb,
            strict_limits=payload.strict_limits,
            language_limit_overrides_json=_serialize_overrides(payload.language_limit_overrides),
        )
        try:
            db.add(problem)
            db.flush()
            problem.problem_code = f"P{1000 + problem.id}"
            db.flush()

            _replace_problem_statements(
                db,
                problem,
                payload.statements,
                actor_user_id=ctx.actor_user.id,
            )
            _replace_problem_tags(db, problem.id, resolved_tags)
            attach_problem_assets(
                db,
                problem=problem,
                actor_user_id=ctx.actor_user.id,
                actor_role=ctx.actor_user.role,
                markdown_texts=_collect_markdown_texts(payload.statements),
            )
            if commit:
                db.commit()
            else:
                db.flush()
        except IntegrityError as exc:
            if commit:
                db.rollback()
            raise ApiError(
                409,
                "PROBLEM_DUPLICATE_EXTERNAL_ID",
                "A problem with the same source_platform and external_id already exists in this scope",
            ) from exc
        except ApiError:
            if commit:
                db.rollback()
            raise

        return _reload_problem_fresh(db, problem)

    if not isinstance(payload, ProblemUpdateRequest):
        raise TypeError("ProblemUpdateRequest required when updating a problem")

    previous_visibility = problem.visibility
    previous_origin_org_id = problem.origin_org_id

    if payload.visibility is not None:
        if payload.visibility == "platform_public" and not ctx.is_super_admin:
            raise ApiError(
                403,
                "FORBIDDEN",
                "Only Super Admin may set visibility to platform_public",
            )
        if (
            payload.visibility != previous_visibility
            and governance_seams.is_problem_in_active_contest(db, problem.id, now_utc=now_utc)
        ):
            raise ApiError(
                409,
                "PROBLEM_IN_ACTIVE_CONTEST",
                "Cannot change problem visibility while referenced by an active contest",
            )
        if previous_visibility == "platform_public" and payload.visibility != "platform_public":
            resolved_demote_org = (
                problem.origin_org_id
                if problem.origin_org_id is not None
                else (origin_org_id if origin_org_id is not None else ctx.effective_org_id)
            )
            if resolved_demote_org is None:
                raise ApiError(
                    400,
                    "ACTING_ORG_REQUIRED",
                    "Organization scope is required for non-public problems",
                )
            if governance_seams.has_cross_org_problem_references(
                db, problem.id, resolved_demote_org
            ):
                raise ApiError(
                    409,
                    "CROSS_ORG_REFERENCES_EXIST",
                    "Cannot demote problem to org_only because other organizations hold historical references; archive it instead",
                )
            problem.origin_org_id = resolved_demote_org
        elif payload.visibility != "platform_public" and problem.origin_org_id is None:
            target_org = origin_org_id if origin_org_id is not None else ctx.effective_org_id
            if target_org is None:
                raise ApiError(
                    400,
                    "ACTING_ORG_REQUIRED",
                    "Organization scope is required for non-public problems",
                )
            problem.origin_org_id = target_org
        problem.visibility = payload.visibility

    if payload.status is not None:
        if (
            payload.status != problem.status
            and payload.status in ("archived", "draft")
            and governance_seams.is_problem_in_active_contest(db, problem.id, now_utc=now_utc)
        ):
            raise ApiError(
                409,
                "PROBLEM_IN_ACTIVE_CONTEST",
                f"Cannot transition problem to '{payload.status}' while referenced by an active contest",
            )
        if payload.status == "published":
            resolved_tc_dir = (
                testcases_dir if testcases_dir is not None else get_settings().testcases_dir
            )
            verify_active_test_bundle_for_publish(
                db,
                problem,
                testcases_dir=resolved_tc_dir,
            )
        problem.status = payload.status

    if payload.difficulty is not None:
        problem.difficulty = payload.difficulty
    if "source_platform" in payload.model_fields_set:
        problem.source_platform = payload.source_platform
    if "external_id" in payload.model_fields_set:
        problem.external_id = payload.external_id
    if "source_url" in payload.model_fields_set:
        problem.source_url = payload.source_url
    if "source_difficulty" in payload.model_fields_set:
        problem.source_difficulty = payload.source_difficulty
    if "contest_series" in payload.model_fields_set:
        problem.contest_series = payload.contest_series
    if "contest_year" in payload.model_fields_set:
        problem.contest_year = payload.contest_year
    if payload.time_limit_ms is not None:
        problem.time_limit_ms = payload.time_limit_ms
    if payload.memory_limit_kb is not None:
        problem.memory_limit_kb = payload.memory_limit_kb
    if payload.strict_limits is not None and payload.strict_limits != problem.strict_limits:
        if governance_seams.is_problem_in_active_contest(db, problem.id, now_utc=now_utc):
            raise ApiError(
                409,
                "PROBLEM_IN_ACTIVE_CONTEST",
                "Cannot change strict_limits while referenced by an active contest",
            )
        problem.strict_limits = payload.strict_limits
    if "language_limit_overrides" in payload.model_fields_set:
        serialized_overrides = _serialize_overrides(payload.language_limit_overrides)
        if (
            serialized_overrides != problem.language_limit_overrides_json
            and governance_seams.is_problem_in_active_contest(db, problem.id, now_utc=now_utc)
        ):
            raise ApiError(
                409,
                "PROBLEM_IN_ACTIVE_CONTEST",
                "Cannot change language_limit_overrides while referenced by an active contest",
            )
        problem.language_limit_overrides_json = serialized_overrides

    resolved_tags: list[int] | None = None
    if payload.tag_ids is not None:
        resolved_tags = _validate_and_resolve_tag_ids(db, payload.tag_ids)

    try:
        db.flush()
        was_org_scoped = (
            previous_visibility != "platform_public" and previous_origin_org_id is not None
        )
        is_org_scoped = (
            problem.visibility != "platform_public" and problem.origin_org_id is not None
        )
        if was_org_scoped != is_org_scoped:
            bundle_bytes = int(
                db.execute(
                    select(func.coalesce(func.sum(TestBundle.total_size_bytes), 0)).where(
                        TestBundle.problem_id == problem.id
                    )
                ).scalar_one()
            )
            if bundle_bytes > 0:
                if was_org_scoped and previous_origin_org_id is not None:
                    db.execute(
                        update(Organization)
                        .where(Organization.id == previous_origin_org_id)
                        .values(
                            storage_used_bytes=case(
                                (Organization.storage_used_bytes >= bundle_bytes, Organization.storage_used_bytes - bundle_bytes),
                                else_=0,
                            )
                        )
                    )
                elif is_org_scoped and problem.origin_org_id is not None:
                    lock_organization(db, problem.origin_org_id)
                    db.execute(
                        update(Organization)
                        .where(Organization.id == problem.origin_org_id)
                        .values(
                            storage_used_bytes=Organization.storage_used_bytes + bundle_bytes
                        )
                    )
        if resolved_tags is not None:
            _replace_problem_tags(db, problem.id, resolved_tags)
        if payload.statements is not None:
            _replace_problem_statements(
                db,
                problem,
                payload.statements,
                actor_user_id=ctx.actor_user.id,
            )
            attach_problem_assets(
                db,
                problem=problem,
                actor_user_id=ctx.actor_user.id,
                actor_role=ctx.actor_user.role,
                markdown_texts=_collect_markdown_texts(payload.statements),
            )
        if commit:
            db.commit()
        else:
            db.flush()
    except IntegrityError as exc:
        if commit:
            db.rollback()
        raise ApiError(
            409,
            "PROBLEM_DUPLICATE_EXTERNAL_ID",
            "A problem with the same source_platform and external_id already exists in this scope",
        ) from exc
    except ApiError:
        if commit:
            db.rollback()
        raise

    return _reload_problem_fresh(db, problem)


def archive_problem(
    db: Session,
    problem: Problem,
    *,
    now_utc: dt.datetime | None = None,
) -> Problem:
    if governance_seams.is_problem_in_active_contest(db, problem.id, now_utc=now_utc):
        raise ApiError(
            409,
            "PROBLEM_IN_ACTIVE_CONTEST",
            "Cannot archive problem while referenced by an active contest",
        )
    problem.status = "archived"
    db.commit()
    return _reload_problem_fresh(db, problem)


def restore_problem(
    db: Session,
    problem: Problem,
    *,
    now_utc: dt.datetime | None = None,
) -> Problem:
    if governance_seams.is_problem_in_active_contest(db, problem.id, now_utc=now_utc):
        raise ApiError(
            409,
            "PROBLEM_IN_ACTIVE_CONTEST",
            "Cannot restore problem to draft while referenced by an active contest",
        )
    problem.status = "draft"
    db.commit()
    return _reload_problem_fresh(db, problem)


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_FILE_HASH_CHUNK_BYTES = 64 * 1024


def _validate_rel_segments(rel_path: str) -> list[str] | None:
    if (
        not isinstance(rel_path, str)
        or not rel_path
        or rel_path.startswith("/")
        or "\\" in rel_path
        or "\x00" in rel_path
    ):
        return None
    parts = rel_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return parts


def _resolve_bundle_dir(testcases_dir: str | Path, storage_path: str) -> Path | None:
    parts = _validate_rel_segments(storage_path)
    if parts is None:
        return None
    root = Path(testcases_dir).resolve()
    if not root.is_dir():
        return None
    cur = root
    for seg in parts:
        cur = cur / seg
        try:
            st = os.lstat(cur)
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return None
    resolved_dir = cur.resolve()
    try:
        rel = resolved_dir.relative_to(root)
    except ValueError:
        return None
    if rel == Path("."):
        return None
    return resolved_dir


def _resolve_bundle_file_path(bundle_dir: Path, rel_path: str) -> Path | None:
    parts = _validate_rel_segments(rel_path)
    if parts is None:
        return None
    cur = bundle_dir
    for seg in parts[:-1]:
        cur = cur / seg
        try:
            st = os.lstat(cur)
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return None
    candidate = cur / parts[-1]
    try:
        st = os.lstat(candidate)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    resolved = candidate.resolve()
    try:
        rel = resolved.relative_to(bundle_dir)
    except ValueError:
        return None
    if rel == Path("."):
        return None
    return resolved


def _read_regular_file_bytes(path: Path, *, max_bytes: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("Path is not a regular file")
        if st.st_size > max_bytes:
            raise OSError("File exceeds maximum allowed size")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise OSError("File exceeds maximum allowed size")
        return data
    finally:
        if fd >= 0:
            os.close(fd)


def _sha256_regular_file(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("Path is not a regular file")
        hasher = hashlib.sha256()
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            while True:
                chunk = handle.read(_FILE_HASH_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()
    finally:
        if fd >= 0:
            os.close(fd)


def _normalize_sha256_hex(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    normalized = raw.strip().lower()
    if not _SHA256_HEX_RE.match(normalized):
        return None
    return normalized


def _verify_manifest_referenced_file(
    bundle_dir: Path,
    *,
    rel_path: Any,
    expected_sha256: Any,
    require_sha256: bool,
    label: str,
) -> None:
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ApiError(
            422,
            "TEST_BUNDLE_CORRUPT",
            f"Active test bundle manifest.json has invalid {label} path",
        )
    file_path = _resolve_bundle_file_path(bundle_dir, rel_path)
    if file_path is None:
        raise ApiError(
            422,
            "TEST_BUNDLE_CORRUPT",
            f"Active test bundle {label} '{rel_path}' is missing or invalid on disk",
        )
    try:
        actual_sha = _sha256_regular_file(file_path)
    except OSError as exc:
        raise ApiError(
            422,
            "TEST_BUNDLE_CORRUPT",
            f"Active test bundle {label} '{rel_path}' is unreadable on disk",
        ) from exc

    if require_sha256 or expected_sha256 is not None:
        normalized_expected = _normalize_sha256_hex(expected_sha256)
        if normalized_expected is None:
            raise ApiError(
                422,
                "TEST_BUNDLE_CORRUPT",
                f"Active test bundle manifest.json has invalid SHA-256 for {label} '{rel_path}'",
            )
        if actual_sha != normalized_expected:
            raise ApiError(
                422,
                "TEST_BUNDLE_CORRUPT",
                f"Active test bundle {label} '{rel_path}' checksum mismatch",
            )


def verify_active_test_bundle_for_publish(
    db: Session,
    problem: Problem,
    *,
    testcases_dir: str | Path,
) -> TestBundle:
    if problem.active_test_bundle_id is None:
        raise ApiError(
            422,
            "TEST_BUNDLE_REQUIRED",
            "A problem cannot be published without a bound test bundle",
        )
    get_bind = getattr(db, "get_bind", None)
    bind = get_bind() if callable(get_bind) else None
    if bind is not None and bind.dialect.name == "mysql":
        bundle = db.execute(
            select(TestBundle)
            .where(TestBundle.id == problem.active_test_bundle_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
    else:
        bundle = db.get(TestBundle, problem.active_test_bundle_id)
    if bundle is None or bundle.problem_id != problem.id or bundle.testcase_count <= 0:
        raise ApiError(
            422,
            "TEST_BUNDLE_REQUIRED",
            "A problem cannot be published without a valid bound test bundle",
        )

    bundle_dir = _resolve_bundle_dir(testcases_dir, bundle.storage_path)
    if bundle_dir is None:
        raise ApiError(
            422,
            "TEST_BUNDLE_REQUIRED",
            "Active test bundle directory is missing on disk",
        )

    manifest_path = _resolve_bundle_file_path(bundle_dir, "manifest.json")
    if manifest_path is None:
        raise ApiError(
            422,
            "TEST_BUNDLE_REQUIRED",
            "Active test bundle manifest.json is missing on disk",
        )

    try:
        raw_manifest = _read_regular_file_bytes(manifest_path, max_bytes=_MAX_MANIFEST_BYTES)
        parsed = json.loads(raw_manifest.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ApiError(
            422,
            "TEST_BUNDLE_CORRUPT",
            "Active test bundle manifest.json is unreadable or invalid JSON",
        ) from exc

    digest = hashlib.sha256(raw_manifest).hexdigest()
    if digest != bundle.manifest_sha256.lower():
        raise ApiError(
            422,
            "TEST_BUNDLE_CORRUPT",
            "Active test bundle manifest.json checksum mismatch",
        )

    cases = parsed.get("cases") if isinstance(parsed, dict) else None
    if (
        not isinstance(parsed, dict)
        or parsed.get("schema_version") != "1.0"
        or not isinstance(cases, list)
        or len(cases) == 0
        or len(cases) != bundle.testcase_count
    ):
        raise ApiError(
            422,
            "TEST_BUNDLE_CORRUPT",
            "Active test bundle manifest.json does not declare valid test cases",
        )

    for idx, case in enumerate(cases):
        if not isinstance(case, dict):
            raise ApiError(
                422,
                "TEST_BUNDLE_CORRUPT",
                f"Active test bundle manifest.json case #{idx + 1} is malformed",
            )
        _verify_manifest_referenced_file(
            bundle_dir,
            rel_path=case.get("input_file"),
            expected_sha256=case.get("input_sha256"),
            require_sha256=True,
            label=f"case #{idx + 1} input_file",
        )
        _verify_manifest_referenced_file(
            bundle_dir,
            rel_path=case.get("output_file"),
            expected_sha256=case.get("output_sha256"),
            require_sha256=True,
            label=f"case #{idx + 1} output_file",
        )

    checker = parsed.get("checker")
    if checker is not None and not isinstance(checker, dict):
        raise ApiError(
            422,
            "TEST_BUNDLE_CORRUPT",
            "Active test bundle manifest.json has invalid checker configuration",
        )
    checker_mode = checker.get("mode") if isinstance(checker, dict) else None
    spj_rel = checker.get("spj_source") if isinstance(checker, dict) else None
    if bundle.checker_type == "custom_spj" or checker_mode == "custom_spj" or spj_rel is not None:
        resolved_spj_rel = "spj/checker.cpp" if spj_rel is None else spj_rel
        _verify_manifest_referenced_file(
            bundle_dir,
            rel_path=resolved_spj_rel,
            expected_sha256=checker.get("spj_sha256") if isinstance(checker, dict) else None,
            require_sha256=True,
            label="checker spj_source",
        )

    return bundle


def test_bundle_to_summary(
    bundle: TestBundle,
    *,
    verifier_username: str | None = None,
) -> TestBundleSummary:
    resolved_verifier_username = verifier_username
    if (
        resolved_verifier_username is None
        and bundle.verified_by is not None
        and "verifier" not in sa_inspect(bundle).unloaded
        and bundle.verifier is not None
    ):
        resolved_verifier_username = bundle.verifier.username
    return TestBundleSummary(
        id=bundle.id,
        bundle_id=bundle.bundle_id,
        version=bundle.version,
        provenance=bundle.provenance,  # type: ignore[arg-type]
        checker_type=bundle.checker_type,
        checker_config=dict(bundle.checker_config_json)
        if isinstance(bundle.checker_config_json, dict)
        else None,
        testcase_count=bundle.testcase_count,
        total_size_bytes=bundle.total_size_bytes,
        manifest_sha256=bundle.manifest_sha256,
        verified_by=bundle.verified_by,
        verified_by_username=resolved_verifier_username,
        verified_at=bundle.verified_at,
        created_at=bundle.created_at,
    )


def publish_problem(
    db: Session,
    problem: Problem,
    *,
    testcases_dir: str | Path | None = None,
) -> Problem:
    resolved_tc_dir = testcases_dir if testcases_dir is not None else get_settings().testcases_dir
    locked_problem = db.execute(
        select(Problem)
        .where(Problem.id == problem.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    verify_active_test_bundle_for_publish(db, locked_problem, testcases_dir=resolved_tc_dir)
    locked_problem.status = "published"
    db.commit()
    return _reload_problem_fresh(db, locked_problem)


def _choose_primary_statement(statements: Sequence[ProblemStatement]) -> ProblemStatement | None:
    if not statements:
        return None
    for preferred in ("zh", "zh-cn", "en"):
        for stmt in statements:
            if stmt.lang == preferred:
                return stmt
    return statements[0]


def get_user_problem_statuses(
    db: Session,
    *,
    user_id: int,
    problem_ids: Sequence[int],
) -> dict[int, UserProblemStatusValue]:
    if not problem_ids:
        return {}
    rows = db.execute(
        select(UserProblemStatus.problem_id, UserProblemStatus.status).where(
            UserProblemStatus.user_id == user_id,
            UserProblemStatus.problem_id.in_(list(problem_ids)),
        )
    ).all()
    out: dict[int, UserProblemStatusValue] = {}
    for pid, status in rows:
        if status in ("ac", "attempted"):
            out[int(pid)] = status  # type: ignore[assignment]
    return out


def get_user_problem_status(
    db: Session,
    *,
    user_id: int,
    problem_id: int,
) -> UserProblemStatusValue:
    return get_user_problem_statuses(db, user_id=user_id, problem_ids=[problem_id]).get(
        problem_id,
        "unattempted",
    )


def problem_to_list_item(
    problem: Problem,
    *,
    user_status: UserProblemStatusValue = "unattempted",
) -> ProblemListItemResponse:
    primary = _choose_primary_statement(problem.statements)
    original_stmt = next((stmt for stmt in problem.statements if stmt.is_original), None)
    if original_stmt is None and problem.statements:
        original_stmt = problem.statements[0]
    zh_translation = next(
        (
            stmt
            for stmt in problem.statements
            if stmt.lang.lower() in ("zh", "zh-cn")
            and (original_stmt is None or stmt.id != original_stmt.id)
        ),
        None,
    )
    tags = sorted(
        (link.tag for link in problem.tag_links if link.tag is not None),
        key=lambda t: (t.parent_id is not None, t.sort_order, t.id),
    )
    return ProblemListItemResponse(
        id=problem.id,
        problem_code=problem.problem_code,
        title=primary.title if primary is not None else problem.problem_code,
        available_langs=[stmt.lang for stmt in problem.statements],
        original_lang=original_stmt.lang if original_stmt is not None else None,
        has_zh_translation=zh_translation is not None,
        translation_stale=bool(zh_translation.is_stale) if zh_translation is not None else False,
        visibility=problem.visibility,
        status=problem.status,
        origin_org_id=problem.origin_org_id,
        created_by=problem.created_by,
        source_platform=problem.source_platform,
        external_id=problem.external_id,
        source_url=problem.source_url,
        source_difficulty=problem.source_difficulty,
        difficulty=problem.difficulty,
        contest_series=problem.contest_series,
        contest_year=problem.contest_year,
        time_limit_ms=problem.time_limit_ms,
        memory_limit_kb=problem.memory_limit_kb,
        strict_limits=bool(problem.strict_limits),
        has_test_bundle=problem.active_test_bundle_id is not None,
        active_test_bundle_id=problem.active_test_bundle_id,
        submission_count=problem.submission_count,
        accepted_count=problem.accepted_count,
        user_status=user_status,
        tags=[topic_tag_to_summary(tag) for tag in tags],
        created_at=problem.created_at,
        updated_at=problem.updated_at,
    )


def problem_to_detail(
    problem: Problem,
    *,
    user_status: UserProblemStatusValue = "unattempted",
) -> ProblemDetailResponse:
    base = problem_to_list_item(problem, user_status=user_status)
    raw_overrides = problem.language_limit_overrides_json
    parsed_overrides: dict[str, LanguageLimitOverridePayload] | None = None
    if isinstance(raw_overrides, dict) and raw_overrides:
        parsed_overrides = {
            lang: LanguageLimitOverridePayload(
                time_limit_ms=cfg.get("time_limit_ms"),
                memory_limit_kb=cfg.get("memory_limit_kb"),
            )
            for lang, cfg in raw_overrides.items()
            if isinstance(cfg, dict)
        }
    eff_raw = compute_all_effective_limits(
        time_limit_ms=problem.time_limit_ms,
        memory_limit_kb=problem.memory_limit_kb,
        strict_limits=bool(problem.strict_limits),
        language_limit_overrides=raw_overrides,
    )
    eff_limits = {
        lang: EffectiveLimitResponse(
            time_limit_ms=vals["time_limit_ms"],
            memory_limit_kb=vals["memory_limit_kb"],
        )
        for lang, vals in eff_raw.items()
    }

    statements_out = [
        ProblemStatementResponse(
            id=stmt.id,
            lang=stmt.lang,
            is_original=bool(stmt.is_original),
            is_stale=bool(stmt.is_stale),
            translation_source=(
                cast(TranslationSource, stmt.translation_source)
                if stmt.translation_source in ("ai_deepseek", "manual")
                else None
            ),
            translated_by=stmt.translated_by,
            title=stmt.title,
            description_md=stmt.description_md,
            input_format_md=stmt.input_format_md,
            output_format_md=stmt.output_format_md,
            constraints_and_hints_md=stmt.constraints_and_hints_md,
            samples=[
                ProblemSamplePayload(
                    input=str(sample.get("input", "")),
                    output=str(sample.get("output", "")),
                    explanation=(
                        str(sample["explanation"])
                        if sample.get("explanation") is not None
                        else None
                    ),
                )
                for sample in (stmt.samples_json or [])
                if isinstance(sample, dict)
            ],
        )
        for stmt in problem.statements
    ]

    bundle = problem.active_test_bundle
    bundle_summary = test_bundle_to_summary(bundle) if isinstance(bundle, TestBundle) else None

    return ProblemDetailResponse(
        **base.model_dump(),
        active_bundle_id=problem.active_test_bundle_id,
        language_limit_overrides=parsed_overrides,
        effective_limits=eff_limits,
        statements=statements_out,
        active_test_bundle=bundle_summary,
    )


def _expand_tag_groups(db: Session, tag_ids: Sequence[int]) -> list[set[int]]:
    deduped = list(dict.fromkeys(tag_ids))
    if not deduped:
        return []
    children_rows = db.execute(
        select(TopicTag.parent_id, TopicTag.id).where(TopicTag.parent_id.in_(deduped))
    ).all()
    children_by_parent: dict[int, set[int]] = defaultdict(set)
    for parent_id, child_id in children_rows:
        if parent_id is not None:
            children_by_parent[parent_id].add(child_id)

    groups: list[set[int]] = []
    for tid in deduped:
        group = {tid}
        group.update(children_by_parent.get(tid, ()))
        groups.append(group)
    return groups


def _build_search_clause(db: Session, raw_q: str) -> Any:
    trimmed = raw_q.strip()
    q_lower = trimmed.lower()
    clauses: list[Any] = [
        func.lower(Problem.problem_code) == q_lower,
        func.lower(Problem.external_id) == q_lower,
    ]

    parsed_ext = parse_external_search_query(trimmed)
    if parsed_ext is not None:
        platform, ext_val = parsed_ext
        if platform is not None:
            clauses.append(
                and_(
                    Problem.source_platform == platform,
                    func.lower(Problem.external_id) == ext_val.lower(),
                )
            )

    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind is not None else "mysql"
    ft_query = build_ngram_boolean_query(trimmed)
    if dialect_name == "mysql" and ft_query is not None:
        title_match = exists(
            select(1).where(
                ProblemStatement.problem_id == Problem.id,
                text(
                    "MATCH(problem_statements.title) AGAINST (:ft_query IN BOOLEAN MODE)"
                ).bindparams(ft_query=ft_query),
            )
        )
    else:
        pattern = f"%{escape_like_pattern(trimmed)}%"
        title_match = exists(
            select(1).where(
                ProblemStatement.problem_id == Problem.id,
                ProblemStatement.title.ilike(pattern, escape="\\"),
            )
        )
    clauses.append(title_match)
    return or_(*clauses)


def list_problems(
    db: Session,
    *,
    ctx: AuthContext,
    mode: str = "browse",
    scoped_org_id: int | None = None,
    q: str | None = None,
    difficulty: str | None = None,
    tag_ids: Sequence[int] | None = None,
    contest_series: str | None = None,
    contest_year: int | None = None,
    source_platform: str | None = None,
    status: str | None = None,
    visibility: str | None = None,
    missing_test_data: bool | None = None,
    page: int = 1,
    page_size: int = 20,
) -> ProblemListResponse:
    filters: list[Any] = []

    if mode == "browse":
        filters.append(Problem.status == "published")
        if ctx.is_super_admin:
            if ctx.effective_org_id is not None:
                filters.append(
                    or_(
                        Problem.visibility == "platform_public",
                        and_(
                            Problem.visibility == "org_only",
                            Problem.origin_org_id == ctx.effective_org_id,
                        ),
                    )
                )
            else:
                filters.append(Problem.visibility == "platform_public")
        else:
            filters.append(
                or_(
                    Problem.visibility == "platform_public",
                    and_(
                        Problem.visibility == "org_only",
                        Problem.origin_org_id == ctx.effective_org_id,
                    ),
                )
            )
    elif mode == "teach":
        assert scoped_org_id is not None
        filters.append(Problem.origin_org_id == scoped_org_id)
        filters.append(Problem.visibility != "platform_public")
        if ctx.actor_user.role == Role.TEACHER:
            filters.append(
                or_(
                    Problem.visibility == "org_only",
                    and_(
                        Problem.visibility == "private",
                        Problem.created_by == ctx.actor_user.id,
                    ),
                )
            )
    elif mode == "admin":
        if not ctx.is_super_admin:
            raise ApiError(403, "FORBIDDEN", "Super Admin role required")
    elif mode == "manage":
        if ctx.actor_user.role == Role.STUDENT:
            raise ApiError(403, "FORBIDDEN", "Insufficient permissions for management view")
        if ctx.is_super_admin:
            if ctx.effective_org_id is not None:
                filters.append(Problem.origin_org_id == ctx.effective_org_id)
                filters.append(Problem.visibility != "platform_public")
        else:
            filters.append(Problem.origin_org_id == ctx.effective_org_id)
            filters.append(Problem.visibility != "platform_public")
            if ctx.actor_user.role == Role.TEACHER:
                filters.append(
                    or_(
                        Problem.visibility == "org_only",
                        and_(
                            Problem.visibility == "private",
                            Problem.created_by == ctx.actor_user.id,
                        ),
                    )
                )
    else:
        raise ValueError(f"Unsupported list mode: {mode!r}")

    if mode != "browse":
        if status:
            filters.append(Problem.status == status)
        if visibility:
            filters.append(Problem.visibility == visibility)
        if missing_test_data is True:
            filters.append(Problem.active_test_bundle_id.is_(None))
        elif missing_test_data is False:
            filters.append(Problem.active_test_bundle_id.is_not(None))

    if difficulty:
        filters.append(Problem.difficulty == difficulty)
    if contest_series:
        filters.append(Problem.contest_series == contest_series.strip())
    if contest_year is not None:
        filters.append(Problem.contest_year == contest_year)
    if source_platform:
        filters.append(Problem.source_platform == source_platform)
    if q and q.strip():
        filters.append(_build_search_clause(db, q))

    if tag_ids:
        for group in _expand_tag_groups(db, tag_ids):
            filters.append(
                exists(
                    select(1).where(
                        ProblemTopicTag.problem_id == Problem.id,
                        ProblemTopicTag.tag_id.in_(group),
                    )
                )
            )

    total = db.execute(select(func.count(Problem.id)).where(*filters)).scalar_one()
    offset = (page - 1) * page_size
    rows = (
        db.execute(
            select(Problem)
            .where(*filters)
            .options(
                selectinload(Problem.statements),
                selectinload(Problem.tag_links).selectinload(ProblemTopicTag.tag),
            )
            .order_by(Problem.id.asc())
            .offset(offset)
            .limit(page_size)
        )
        .scalars()
        .all()
    )

    statuses_by_problem = get_user_problem_statuses(
        db,
        user_id=ctx.actor_user.id,
        problem_ids=[row.id for row in rows],
    )

    return ProblemListResponse(
        items=[
            problem_to_list_item(
                row,
                user_status=statuses_by_problem.get(row.id, "unattempted"),
            )
            for row in rows
        ],
        total=int(total),
        page=page,
        page_size=page_size,
    )
