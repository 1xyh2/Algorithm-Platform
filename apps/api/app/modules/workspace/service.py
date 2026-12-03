from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models.org_user import User, utc_now
from app.models.problem import Problem
from app.models.workspace import WorkspaceFileContent, WorkspaceNode
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext
from app.modules.problems.service import can_view_problem, get_visible_problem_or_404
from app.modules.workspace.domain import (
    MAX_FILE_BYTES,
    MAX_FILES_PER_USER,
    MAX_FOLDER_DEPTH,
    MAX_TOTAL_BYTES,
    PROBLEMS_FOLDER_NAME,
    WorkspaceValidationError,
    build_problem_solution_filename,
    build_unique_filename,
    build_unique_folder_name,
    compute_folder_depth,
    compute_subtree_folder_height,
    get_starter_template,
    is_descendant,
    measure_content,
    normalize_preferred_language,
    resolve_file_language,
    validate_node_name,
)
from app.modules.workspace.schemas import (
    WorkspaceEnsureProblemFileRequest,
    WorkspaceFileCreateRequest,
    WorkspaceFileDetailResponse,
    WorkspaceFileDuplicateRequest,
    WorkspaceFileSaveRequest,
    WorkspaceFolderCreateRequest,
    WorkspaceNodePatchRequest,
    WorkspaceNodePurgeResponse,
    WorkspaceNodeResponse,
    WorkspaceNodeRestoreRequest,
    WorkspaceNodeRestoreResponse,
    WorkspaceQuotaResponse,
    WorkspaceSoftDeleteResponse,
    WorkspaceTreeResponse,
)


def _raise_validation_error(exc: WorkspaceValidationError) -> ApiError:
    return ApiError(422, exc.code, exc.detail)


def _owner_predicates(ctx: AuthContext) -> list[Any]:
    predicates: list[Any] = [WorkspaceNode.user_id == ctx.actor_user.id]
    if ctx.actor_user.org_id is None:
        predicates.append(WorkspaceNode.org_id.is_(None))
    else:
        predicates.append(WorkspaceNode.org_id == ctx.actor_user.org_id)
    return predicates


def _lock_user_workspace(db: Session, user_id: int) -> None:
    locked = db.execute(
        select(User.id).where(User.id == user_id).with_for_update()
    ).scalar_one_or_none()
    if locked is None:
        raise ApiError(404, "USER_NOT_FOUND", "User not found")


def _load_user_nodes(db: Session, ctx: AuthContext) -> list[WorkspaceNode]:
    return list(
        db.execute(
            select(WorkspaceNode)
            .where(*_owner_predicates(ctx))
            .order_by(
                WorkspaceNode.parent_key.asc(),
                WorkspaceNode.node_type.desc(),
                WorkspaceNode.name.asc(),
                WorkspaceNode.id.asc(),
            )
        )
        .scalars()
        .all()
    )


def _pick_problem_title(problem: Problem) -> str:
    if not problem.statements:
        return problem.problem_code
    for preferred in ("zh", "zh-cn", "en"):
        for stmt in problem.statements:
            if stmt.lang.lower() == preferred:
                return stmt.title
    return problem.statements[0].title


def _load_visible_problem_meta(
    db: Session,
    ctx: AuthContext,
    problem_ids: set[int],
) -> dict[int, tuple[str, str]]:
    if not problem_ids:
        return {}
    problems = (
        db.execute(
            select(Problem)
            .options(selectinload(Problem.statements))
            .where(Problem.id.in_(problem_ids))
        )
        .scalars()
        .all()
    )
    meta: dict[int, tuple[str, str]] = {}
    for problem in problems:
        if can_view_problem(ctx, problem):
            meta[problem.id] = (problem.problem_code, _pick_problem_title(problem))
    return meta


def _compute_paths(nodes: list[WorkspaceNode]) -> dict[int, str]:
    by_id = {node.id: node for node in nodes}
    cache: dict[int, str] = {}

    def resolve(node_id: int, visiting: set[int]) -> str:
        if node_id in cache:
            return cache[node_id]
        node = by_id[node_id]
        if node.parent_id is None or node.parent_id not in by_id or node.parent_id in visiting:
            path = node.name
        else:
            visiting.add(node_id)
            parent_path = resolve(node.parent_id, visiting)
            visiting.remove(node_id)
            path = f"{parent_path}/{node.name}"
        cache[node_id] = path
        return path

    for node in nodes:
        resolve(node.id, set())
    return cache


def _node_to_response(
    node: WorkspaceNode,
    *,
    path: str,
    problem_meta: dict[int, tuple[str, str]],
) -> WorkspaceNodeResponse:
    problem_code: str | None = None
    problem_title: str | None = None
    if node.problem_id is not None and node.problem_id in problem_meta:
        problem_code, problem_title = problem_meta[node.problem_id]
    return WorkspaceNodeResponse(
        id=node.id,
        parent_id=node.parent_id,
        node_type=node.node_type,  # type: ignore[arg-type]
        name=node.name,
        path=path,
        language=node.language,  # type: ignore[arg-type]
        problem_id=node.problem_id,
        problem_code=problem_code,
        problem_title=problem_title,
        version=node.version,
        size_bytes=node.size_bytes,
        deleted_at=node.deleted_at,
        created_at=node.created_at,
        updated_at=node.updated_at,
    )


def _compute_quota(nodes: list[WorkspaceNode]) -> WorkspaceQuotaResponse:
    active_files = 0
    trash_files = 0
    total_bytes = 0
    for node in nodes:
        if node.node_type != "file":
            continue
        total_bytes += node.size_bytes
        if node.deleted_at is None:
            active_files += 1
        else:
            trash_files += 1
    return WorkspaceQuotaResponse(
        file_count=active_files + trash_files,
        active_file_count=active_files,
        trash_file_count=trash_files,
        max_files=MAX_FILES_PER_USER,
        total_size_bytes=total_bytes,
        max_total_bytes=MAX_TOTAL_BYTES,
        max_file_bytes=MAX_FILE_BYTES,
        max_depth=MAX_FOLDER_DEPTH,
    )


def _active_parent_maps(
    nodes: list[WorkspaceNode],
) -> tuple[dict[int, WorkspaceNode], dict[int, int | None], dict[int | None, list[tuple[int, str]]]]:
    active_by_id: dict[int, WorkspaceNode] = {}
    parent_by_id: dict[int, int | None] = {}
    children_by_parent: dict[int | None, list[tuple[int, str]]] = defaultdict(list)
    for node in nodes:
        if node.deleted_at is not None:
            continue
        active_by_id[node.id] = node
        parent_by_id[node.id] = node.parent_id
        children_by_parent[node.parent_id].append((node.id, node.node_type))
    return active_by_id, parent_by_id, children_by_parent


def _active_sibling_names(
    nodes: list[WorkspaceNode],
    parent_id: int | None,
    *,
    exclude_node_id: int | None = None,
) -> set[str]:
    return {
        node.name
        for node in nodes
        if node.deleted_at is None
        and node.parent_id == parent_id
        and node.id != exclude_node_id
    }


def _assert_active_parent_folder(
    active_by_id: dict[int, WorkspaceNode],
    parent_id: int | None,
) -> WorkspaceNode | None:
    if parent_id is None:
        return None
    parent = active_by_id.get(parent_id)
    if parent is None:
        raise ApiError(404, "WORKSPACE_PARENT_NOT_FOUND", "Parent folder not found")
    if parent.node_type != "folder":
        raise ApiError(422, "WORKSPACE_PARENT_NOT_FOLDER", "Parent node must be a folder")
    return parent


def _assert_file_quotas(
    nodes: list[WorkspaceNode],
    *,
    added_files: int,
    delta_bytes: int,
) -> None:
    quota = _compute_quota(nodes)
    if quota.file_count + added_files > MAX_FILES_PER_USER:
        raise ApiError(
            422,
            "WORKSPACE_FILE_LIMIT_EXCEEDED",
            f"Workspace file limit of {MAX_FILES_PER_USER} files (including Trash) exceeded",
        )
    if quota.total_size_bytes + delta_bytes > MAX_TOTAL_BYTES:
        raise ApiError(
            422,
            "WORKSPACE_STORAGE_QUOTA_EXCEEDED",
            f"Workspace total storage limit of {MAX_TOTAL_BYTES} bytes (including Trash) exceeded",
        )


def _build_file_detail(
    db: Session,
    ctx: AuthContext,
    node: WorkspaceNode,
    content_row: WorkspaceFileContent,
    all_nodes: list[WorkspaceNode] | None = None,
) -> WorkspaceFileDetailResponse:
    nodes_for_path = all_nodes if all_nodes is not None else _load_user_nodes(db, ctx)
    paths = _compute_paths(nodes_for_path)
    problem_ids = {node.problem_id} if node.problem_id is not None else set()
    problem_meta = _load_visible_problem_meta(db, ctx, problem_ids)
    return WorkspaceFileDetailResponse(
        node=_node_to_response(
            node,
            path=paths.get(node.id, node.name),
            problem_meta=problem_meta,
        ),
        content=content_row.content,
        version=node.version,
        size_bytes=content_row.size_bytes,
        sha256=content_row.sha256,
        updated_at=node.updated_at,
    )


def _build_conflict_error(
    db: Session,
    ctx: AuthContext,
    node: WorkspaceNode,
    expected_version: int,
) -> ApiError:
    content_row = db.get(WorkspaceFileContent, node.id)
    if content_row is None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file not found")
    detail = _build_file_detail(db, ctx, node, content_row)
    payload = detail.model_dump(mode="json")
    return ApiError(
        409,
        "WORKSPACE_VERSION_CONFLICT",
        f"File was updated elsewhere (expected version {expected_version}, latest is {node.version})",
        extra=payload,
    )


def get_workspace_tree(db: Session, ctx: AuthContext) -> WorkspaceTreeResponse:
    nodes = _load_user_nodes(db, ctx)
    paths = _compute_paths(nodes)
    problem_ids = {node.problem_id for node in nodes if node.problem_id is not None}
    problem_meta = _load_visible_problem_meta(db, ctx, problem_ids)

    active_responses: list[WorkspaceNodeResponse] = []
    trash_responses: list[WorkspaceNodeResponse] = []
    for node in nodes:
        resp = _node_to_response(
            node,
            path=paths.get(node.id, node.name),
            problem_meta=problem_meta,
        )
        if node.deleted_at is None:
            active_responses.append(resp)
        else:
            trash_responses.append(resp)

    trash_responses.sort(
        key=lambda item: (item.deleted_at or item.updated_at, item.id),
        reverse=True,
    )
    return WorkspaceTreeResponse(
        nodes=active_responses,
        trash=trash_responses,
        quota=_compute_quota(nodes),
    )


def create_folder(
    db: Session,
    ctx: AuthContext,
    payload: WorkspaceFolderCreateRequest,
) -> tuple[WorkspaceNodeResponse, bool]:
    try:
        name = validate_node_name(payload.name, "folder")
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)
    active_by_id, parent_by_id, _children = _active_parent_maps(nodes)
    _assert_active_parent_folder(active_by_id, payload.parent_id)

    for existing in active_by_id.values():
        if existing.parent_id == payload.parent_id and existing.name.lower() == name.lower():
            if payload.idempotent and existing.node_type == "folder":
                paths = _compute_paths(nodes)
                return _node_to_response(existing, path=paths[existing.id], problem_meta={}), False
            raise ApiError(
                409,
                "WORKSPACE_NAME_CONFLICT",
                f"An item named '{name}' already exists in this folder",
            )

    try:
        parent_depth = compute_folder_depth(payload.parent_id, parent_by_id)
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    if parent_depth + 1 > MAX_FOLDER_DEPTH:
        raise ApiError(
            422,
            "WORKSPACE_MAX_DEPTH_EXCEEDED",
            f"Folder depth cannot exceed {MAX_FOLDER_DEPTH} levels",
        )

    now = utc_now()
    folder = WorkspaceNode(
        org_id=ctx.actor_user.org_id,
        user_id=ctx.actor_user.id,
        parent_id=payload.parent_id,
        node_type="folder",
        name=name,
        language=None,
        problem_id=None,
        version=1,
        size_bytes=0,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    db.add(folder)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "WORKSPACE_NAME_CONFLICT",
            f"An item named '{name}' already exists in this folder",
        ) from exc

    db.refresh(folder)
    nodes.append(folder)
    paths = _compute_paths(nodes)
    return _node_to_response(folder, path=paths[folder.id], problem_meta={}), True


def create_file(
    db: Session,
    ctx: AuthContext,
    payload: WorkspaceFileCreateRequest,
) -> WorkspaceFileDetailResponse:
    try:
        name = validate_node_name(payload.name, "file")
        language = resolve_file_language(name, payload.language)
        raw_content = (
            payload.content if payload.content is not None else get_starter_template(language)
        )
        size_bytes, sha256 = measure_content(raw_content)
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    bound_problem_id: int | None = None
    if payload.problem_id is not None:
        problem = get_visible_problem_or_404(db, ctx, str(payload.problem_id))
        bound_problem_id = problem.id

    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)
    active_by_id, _parent_by_id, _children = _active_parent_maps(nodes)
    _assert_active_parent_folder(active_by_id, payload.parent_id)
    _assert_file_quotas(nodes, added_files=1, delta_bytes=size_bytes)

    sibling_names_lower = {
        sib.lower() for sib in _active_sibling_names(nodes, payload.parent_id)
    }
    if name.lower() in sibling_names_lower:
        raise ApiError(
            409,
            "WORKSPACE_NAME_CONFLICT",
            f"An item named '{name}' already exists in this folder",
        )

    now = utc_now()
    node = WorkspaceNode(
        org_id=ctx.actor_user.org_id,
        user_id=ctx.actor_user.id,
        parent_id=payload.parent_id,
        node_type="file",
        name=name,
        language=language,
        problem_id=bound_problem_id,
        version=1,
        size_bytes=size_bytes,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    db.add(node)
    try:
        db.flush()
        content_row = WorkspaceFileContent(
            node_id=node.id,
            content=raw_content,
            size_bytes=size_bytes,
            sha256=sha256,
            updated_at=now,
        )
        db.add(content_row)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "WORKSPACE_NAME_CONFLICT",
            f"An item named '{name}' already exists in this folder",
        ) from exc

    db.refresh(node)
    db.refresh(content_row)
    nodes.append(node)
    return _build_file_detail(db, ctx, node, content_row, all_nodes=nodes)


def ensure_problem_file(
    db: Session,
    ctx: AuthContext,
    id_or_code: str,
    payload: WorkspaceEnsureProblemFileRequest,
) -> tuple[WorkspaceFileDetailResponse, bool]:
    problem = get_visible_problem_or_404(db, ctx, id_or_code)

    if payload.language is not None:
        target_language = payload.language
        try:
            get_starter_template(target_language)
        except WorkspaceValidationError as exc:
            raise _raise_validation_error(exc) from exc
    else:
        target_language = normalize_preferred_language(ctx.actor_user.preferred_language)

    try:
        raw_content = (
            payload.content
            if payload.content is not None
            else get_starter_template(target_language)
        )
        size_bytes, sha256 = measure_content(raw_content)
        if payload.name is not None:
            requested_name = validate_node_name(payload.name, "file")
            target_language = resolve_file_language(requested_name, payload.language)
        else:
            requested_name = build_problem_solution_filename(problem.problem_code, target_language)
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)

    if not payload.create_new and payload.content is None:
        for existing in nodes:
            if (
                existing.deleted_at is None
                and existing.node_type == "file"
                and existing.problem_id == problem.id
                and existing.language == target_language
            ):
                content_row = db.get(WorkspaceFileContent, existing.id)
                if content_row is not None:
                    return _build_file_detail(db, ctx, existing, content_row, all_nodes=nodes), False

    _assert_file_quotas(nodes, added_files=1, delta_bytes=size_bytes)

    problems_folder: WorkspaceNode | None = None
    for existing in nodes:
        if (
            existing.deleted_at is None
            and existing.parent_id is None
            and existing.node_type == "folder"
            and existing.name.lower() == PROBLEMS_FOLDER_NAME.lower()
        ):
            problems_folder = existing
            break

    now = utc_now()
    if problems_folder is None:
        problems_folder = WorkspaceNode(
            org_id=ctx.actor_user.org_id,
            user_id=ctx.actor_user.id,
            parent_id=None,
            node_type="folder",
            name=PROBLEMS_FOLDER_NAME,
            language=None,
            problem_id=None,
            version=1,
            size_bytes=0,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        db.add(problems_folder)
        db.flush()
        nodes.append(problems_folder)

    sibling_names = _active_sibling_names(nodes, problems_folder.id)
    final_name = build_unique_filename(requested_name, sibling_names)

    node = WorkspaceNode(
        org_id=ctx.actor_user.org_id,
        user_id=ctx.actor_user.id,
        parent_id=problems_folder.id,
        node_type="file",
        name=final_name,
        language=target_language,
        problem_id=problem.id,
        version=1,
        size_bytes=size_bytes,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    db.add(node)
    try:
        db.flush()
        content_row = WorkspaceFileContent(
            node_id=node.id,
            content=raw_content,
            size_bytes=size_bytes,
            sha256=sha256,
            updated_at=now,
        )
        db.add(content_row)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "WORKSPACE_NAME_CONFLICT",
            f"Could not create '{final_name}' under '{PROBLEMS_FOLDER_NAME}/'",
        ) from exc

    db.refresh(node)
    db.refresh(content_row)
    nodes.append(node)
    return _build_file_detail(db, ctx, node, content_row, all_nodes=nodes), True


def get_file_detail(
    db: Session,
    ctx: AuthContext,
    node_id: int,
    *,
    include_trash: bool = False,
) -> WorkspaceFileDetailResponse:
    predicates = [
        *_owner_predicates(ctx),
        WorkspaceNode.id == node_id,
        WorkspaceNode.node_type == "file",
    ]
    if not include_trash:
        predicates.append(WorkspaceNode.deleted_at.is_(None))
    node = db.execute(select(WorkspaceNode).where(*predicates)).scalar_one_or_none()
    if node is None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file not found")
    content_row = db.get(WorkspaceFileContent, node.id)
    if content_row is None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file content not found")
    return _build_file_detail(db, ctx, node, content_row)


def save_file_content(
    db: Session,
    ctx: AuthContext,
    node_id: int,
    payload: WorkspaceFileSaveRequest,
) -> WorkspaceFileDetailResponse:
    try:
        size_bytes, sha256 = measure_content(payload.content)
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)
    node = next(
        (n for n in nodes if n.id == node_id and n.node_type == "file" and n.deleted_at is None),
        None,
    )
    if node is None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file not found")

    try:
        next_language = resolve_file_language(
            node.name,
            payload.language,
            current_language=node.language,
        )
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    if not payload.force_overwrite and node.version != payload.expected_version:
        raise _build_conflict_error(db, ctx, node, payload.expected_version)

    delta_bytes = size_bytes - node.size_bytes
    if delta_bytes > 0:
        _assert_file_quotas(nodes, added_files=0, delta_bytes=delta_bytes)

    now = utc_now()
    update_stmt = (
        update(WorkspaceNode)
        .where(
            WorkspaceNode.id == node.id,
            *_owner_predicates(ctx),
            WorkspaceNode.node_type == "file",
            WorkspaceNode.deleted_at.is_(None),
        )
        .values(
            version=WorkspaceNode.version + 1,
            size_bytes=size_bytes,
            language=next_language,
            updated_at=now,
        )
    )
    if not payload.force_overwrite:
        update_stmt = update_stmt.where(WorkspaceNode.version == payload.expected_version)

    result = db.execute(update_stmt)
    if result.rowcount != 1:
        db.rollback()
        fresh = db.execute(
            select(WorkspaceNode).where(
                *_owner_predicates(ctx),
                WorkspaceNode.id == node_id,
                WorkspaceNode.node_type == "file",
                WorkspaceNode.deleted_at.is_(None),
            )
        ).scalar_one_or_none()
        if fresh is None:
            raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file not found")
        raise _build_conflict_error(db, ctx, fresh, payload.expected_version)

    db.execute(
        update(WorkspaceFileContent)
        .where(WorkspaceFileContent.node_id == node.id)
        .values(
            content=payload.content,
            size_bytes=size_bytes,
            sha256=sha256,
            updated_at=now,
        )
    )
    db.commit()

    db.expire(node)
    fresh_node = db.get(WorkspaceNode, node.id)
    fresh_content = db.get(WorkspaceFileContent, node.id)
    assert fresh_node is not None and fresh_content is not None
    return _build_file_detail(db, ctx, fresh_node, fresh_content)


def patch_node(
    db: Session,
    ctx: AuthContext,
    node_id: int,
    payload: WorkspaceNodePatchRequest,
) -> WorkspaceNodeResponse:
    fields = payload.model_fields_set

    bound_problem_id: int | None = None
    if "problem_id" in fields and payload.problem_id is not None:
        problem = get_visible_problem_or_404(db, ctx, str(payload.problem_id))
        bound_problem_id = problem.id

    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)
    active_by_id, parent_by_id, children_by_parent = _active_parent_maps(nodes)
    node = active_by_id.get(node_id)
    if node is None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace node not found")

    if node.node_type == "folder":
        if "language" in fields and payload.language is not None:
            raise ApiError(422, "FOLDER_LANGUAGE_NOT_ALLOWED", "Folders cannot have a language")
        if "problem_id" in fields and payload.problem_id is not None:
            raise ApiError(422, "FOLDER_PROBLEM_BINDING_NOT_ALLOWED", "Folders cannot bind a problem")

    next_name = node.name
    if "name" in fields:
        if payload.name is None:
            raise ApiError(422, "INVALID_NODE_NAME", "Name must not be null")
        try:
            next_name = validate_node_name(payload.name, node.node_type)
        except WorkspaceValidationError as exc:
            raise _raise_validation_error(exc) from exc

    next_language = node.language
    if node.node_type == "file" and ("name" in fields or "language" in fields):
        requested_lang = payload.language if "language" in fields else None
        if "language" in fields and payload.language is None:
            raise ApiError(422, "INVALID_WORKSPACE_LANGUAGE", "File language must not be null")
        try:
            next_language = resolve_file_language(
                next_name,
                requested_lang,
                current_language=node.language,
            )
        except WorkspaceValidationError as exc:
            raise _raise_validation_error(exc) from exc

    next_parent_id = node.parent_id
    if "parent_id" in fields:
        next_parent_id = payload.parent_id
        _assert_active_parent_folder(active_by_id, next_parent_id)
        if node.node_type == "folder":
            if next_parent_id == node.id or is_descendant(next_parent_id, node.id, parent_by_id):
                raise ApiError(
                    422,
                    "WORKSPACE_CYCLE_DETECTED",
                    "Cannot move a folder into itself or one of its descendants",
                )
            try:
                target_parent_depth = compute_folder_depth(next_parent_id, parent_by_id)
            except WorkspaceValidationError as exc:
                raise _raise_validation_error(exc) from exc
            subtree_height = compute_subtree_folder_height(node.id, children_by_parent)
            if target_parent_depth + subtree_height > MAX_FOLDER_DEPTH:
                raise ApiError(
                    422,
                    "WORKSPACE_MAX_DEPTH_EXCEEDED",
                    f"Moving this folder would exceed maximum folder depth of {MAX_FOLDER_DEPTH}",
                )

    sibling_names_lower = {
        sib.lower()
        for sib in _active_sibling_names(nodes, next_parent_id, exclude_node_id=node.id)
    }
    if next_name.lower() in sibling_names_lower:
        raise ApiError(
            409,
            "WORKSPACE_NAME_CONFLICT",
            f"An item named '{next_name}' already exists in the destination folder",
        )

    node.name = next_name
    node.parent_id = next_parent_id
    node.language = next_language
    if "problem_id" in fields:
        node.problem_id = bound_problem_id
    node.updated_at = utc_now()

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "WORKSPACE_NAME_CONFLICT",
            f"An item named '{next_name}' already exists in the destination folder",
        ) from exc

    db.refresh(node)
    updated_nodes = _load_user_nodes(db, ctx)
    paths = _compute_paths(updated_nodes)
    problem_ids = {node.problem_id} if node.problem_id is not None else set()
    problem_meta = _load_visible_problem_meta(db, ctx, problem_ids)
    return _node_to_response(node, path=paths.get(node.id, node.name), problem_meta=problem_meta)


def duplicate_file(
    db: Session,
    ctx: AuthContext,
    node_id: int,
    payload: WorkspaceFileDuplicateRequest,
) -> WorkspaceFileDetailResponse:
    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)
    active_by_id, _parent_by_id, _children = _active_parent_maps(nodes)
    source = active_by_id.get(node_id)
    if source is None or source.node_type != "file":
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file not found")

    source_content = db.get(WorkspaceFileContent, source.id)
    if source_content is None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file content not found")

    target_parent_id = (
        payload.parent_id
        if "parent_id" in payload.model_fields_set
        else source.parent_id
    )
    _assert_active_parent_folder(active_by_id, target_parent_id)

    sibling_names = _active_sibling_names(nodes, target_parent_id)
    try:
        if payload.name is not None:
            final_name = validate_node_name(payload.name, "file")
            if final_name.lower() in {s.lower() for s in sibling_names}:
                raise ApiError(
                    409,
                    "WORKSPACE_NAME_CONFLICT",
                    f"An item named '{final_name}' already exists in this folder",
                )
        else:
            final_name = build_unique_filename(
                source.name,
                sibling_names,
                prefer_copy_suffix=True,
            )
        target_language = resolve_file_language(
            final_name,
            payload.language,
            current_language=source.language,
        )
        raw_content = payload.content if payload.content is not None else source_content.content
        size_bytes, sha256 = measure_content(raw_content)
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    _assert_file_quotas(nodes, added_files=1, delta_bytes=size_bytes)

    now = utc_now()
    copy_node = WorkspaceNode(
        org_id=ctx.actor_user.org_id,
        user_id=ctx.actor_user.id,
        parent_id=target_parent_id,
        node_type="file",
        name=final_name,
        language=target_language,
        problem_id=source.problem_id,
        version=1,
        size_bytes=size_bytes,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    db.add(copy_node)
    try:
        db.flush()
        copy_content = WorkspaceFileContent(
            node_id=copy_node.id,
            content=raw_content,
            size_bytes=size_bytes,
            sha256=sha256,
            updated_at=now,
        )
        db.add(copy_content)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "WORKSPACE_NAME_CONFLICT",
            f"An item named '{final_name}' already exists in this folder",
        ) from exc

    db.refresh(copy_node)
    db.refresh(copy_content)
    nodes.append(copy_node)
    return _build_file_detail(db, ctx, copy_node, copy_content, all_nodes=nodes)


def soft_delete_node(
    db: Session,
    ctx: AuthContext,
    node_id: int,
) -> WorkspaceSoftDeleteResponse:
    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)
    active_by_id, _parent_by_id, children_by_parent = _active_parent_maps(nodes)
    target = active_by_id.get(node_id)
    if target is None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace node not found")

    to_delete: list[int] = []
    stack = [target.id]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        to_delete.append(current)
        for child_id, _child_type in children_by_parent.get(current, ()):
            stack.append(child_id)

    now = utc_now()
    db.execute(
        update(WorkspaceNode)
        .where(WorkspaceNode.id.in_(to_delete), *_owner_predicates(ctx))
        .values(deleted_at=now, updated_at=now)
    )
    db.commit()
    return WorkspaceSoftDeleteResponse(deleted_ids=to_delete, deleted_at=now)


def restore_node(
    db: Session,
    ctx: AuthContext,
    node_id: int,
    payload: WorkspaceNodeRestoreRequest,
) -> WorkspaceNodeRestoreResponse:
    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)
    by_id = {n.id: n for n in nodes}
    target = by_id.get(node_id)
    if target is None or target.deleted_at is None:
        raise ApiError(404, "WORKSPACE_TRASH_NODE_NOT_FOUND", "Deleted workspace item not found")

    active_by_id, active_parent_by_id, _active_children = _active_parent_maps(nodes)

    restored_to_root = False
    if payload.restore_to_root:
        target_parent_id = None
        restored_to_root = target.parent_id is not None
    elif "parent_id" in payload.model_fields_set:
        target_parent_id = payload.parent_id
        _assert_active_parent_folder(active_by_id, target_parent_id)
    elif target.parent_id is None:
        target_parent_id = None
    elif target.parent_id in active_by_id and active_by_id[target.parent_id].node_type == "folder":
        target_parent_id = target.parent_id
    else:
        target_parent_id = None
        restored_to_root = True

    if payload.name is not None:
        try:
            target_name = validate_node_name(payload.name, target.node_type)
            if target.node_type == "file":
                resolve_file_language(target_name, current_language=target.language)
        except WorkspaceValidationError as exc:
            raise _raise_validation_error(exc) from exc
    else:
        target_name = target.name

    sibling_names = _active_sibling_names(nodes, target_parent_id)
    if target_name.lower() in {s.lower() for s in sibling_names}:
        suggested = (
            build_unique_filename(target_name, sibling_names)
            if target.node_type == "file"
            else build_unique_folder_name(target_name, sibling_names)
        )
        raise ApiError(
            409,
            "WORKSPACE_RESTORE_NAME_CONFLICT",
            f"An active item named '{target_name}' already exists in the restore destination",
            extra={
                "suggested_name": suggested,
                "target_parent_id": target_parent_id,
                "restored_to_root": restored_to_root,
            },
        )

    batch_deleted_at = target.deleted_at
    trash_children: dict[int | None, list[WorkspaceNode]] = defaultdict(list)
    for n in nodes:
        if n.deleted_at is not None:
            trash_children[n.parent_id].append(n)

    restore_nodes: list[WorkspaceNode] = []
    restore_children_map: dict[int | None, list[tuple[int, str]]] = defaultdict(list)
    stack = [target]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if current.id in seen:
            continue
        seen.add(current.id)
        restore_nodes.append(current)
        if current.node_type == "folder":
            for child in trash_children.get(current.id, ()):
                if child.deleted_at == batch_deleted_at:
                    restore_children_map[current.id].append((child.id, child.node_type))
                    stack.append(child)

    if target.node_type == "folder":
        try:
            target_parent_depth = compute_folder_depth(target_parent_id, active_parent_by_id)
        except WorkspaceValidationError as exc:
            raise _raise_validation_error(exc) from exc
        subtree_height = compute_subtree_folder_height(target.id, restore_children_map)
        if target_parent_depth + subtree_height > MAX_FOLDER_DEPTH:
            raise ApiError(
                422,
                "WORKSPACE_MAX_DEPTH_EXCEEDED",
                f"Restoring this folder would exceed maximum folder depth of {MAX_FOLDER_DEPTH}",
            )

    now = utc_now()
    target.parent_id = target_parent_id
    target.name = target_name
    if target.node_type == "file":
        target.language = resolve_file_language(target_name, current_language=target.language)
    for item in restore_nodes:
        item.deleted_at = None
        item.updated_at = now

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "WORKSPACE_RESTORE_NAME_CONFLICT",
            f"Could not restore '{target_name}' due to an active name conflict",
        ) from exc

    db.refresh(target)
    updated_nodes = _load_user_nodes(db, ctx)
    paths = _compute_paths(updated_nodes)
    problem_ids = {target.problem_id} if target.problem_id is not None else set()
    problem_meta = _load_visible_problem_meta(db, ctx, problem_ids)
    return WorkspaceNodeRestoreResponse(
        restored_ids=[item.id for item in restore_nodes],
        restored_to_root=restored_to_root,
        node=_node_to_response(
            target,
            path=paths.get(target.id, target.name),
            problem_meta=problem_meta,
        ),
    )


def purge_node(
    db: Session,
    ctx: AuthContext,
    node_id: int,
) -> WorkspaceNodePurgeResponse:
    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)
    by_id = {n.id: n for n in nodes}
    target = by_id.get(node_id)
    if target is None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace node not found")
    if target.deleted_at is None:
        raise ApiError(
            409,
            "WORKSPACE_NOT_IN_TRASH",
            "Move the item to Trash before permanently purging it",
        )

    children_by_parent: dict[int | None, list[WorkspaceNode]] = defaultdict(list)
    for n in nodes:
        children_by_parent[n.parent_id].append(n)

    to_purge: list[int] = []
    stack = [target]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if current.id in seen:
            continue
        seen.add(current.id)
        if current.deleted_at is None:
            raise ApiError(
                409,
                "WORKSPACE_NOT_IN_TRASH",
                "Cannot purge folder containing active items",
            )
        to_purge.append(current.id)
        for child in children_by_parent.get(current.id, ()):
            stack.append(child)

    db.execute(
        update(WorkspaceNode)
        .where(WorkspaceNode.id.in_(to_purge), *_owner_predicates(ctx))
        .values(parent_id=None)
    )
    db.execute(
        delete(WorkspaceNode).where(WorkspaceNode.id.in_(to_purge), *_owner_predicates(ctx))
    )
    db.commit()
    return WorkspaceNodePurgeResponse(purged_ids=to_purge)
