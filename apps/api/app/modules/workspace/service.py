from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.org_user import User, utc_now
from app.models.problem import Problem, ProblemStatement
from app.models.workspace import WorkspaceFileContent, WorkspaceNode
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext, Role
from app.modules.problems.service import get_visible_problem_or_404
from app.modules.workspace.domain import (
    MAX_FILE_BYTES,
    MAX_FILES_PER_USER,
    MAX_FOLDER_DEPTH,
    MAX_TOTAL_BYTES,
    PROBLEMS_FOLDER_NAME,
    WorkspaceValidationError,
    build_problem_solution_filename,
    compute_folder_depth,
    compute_subtree_folder_height,
    get_starter_template,
    is_descendant,
    iter_unique_name_candidates,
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
    WorkspaceNodeDuplicateRequest,
    WorkspaceNodeDuplicateResponse,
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
    if db.in_transaction():
        db.rollback()
    db.expire_all()
    locked = db.execute(
        select(User.id).where(User.id == user_id).with_for_update()
    ).scalar_one_or_none()
    if locked is None:
        raise ApiError(404, "USER_NOT_FOUND", "User not found")


def _lock_nodes_by_ids(
    db: Session,
    ctx: AuthContext,
    node_ids: Iterable[int | None],
) -> dict[int, WorkspaceNode]:
    sorted_ids = sorted({nid for nid in node_ids if nid is not None})
    if not sorted_ids:
        return {}
    rows = (
        db.execute(
            select(WorkspaceNode)
            .where(
                WorkspaceNode.id.in_(sorted_ids),
                *_owner_predicates(ctx),
            )
            .order_by(WorkspaceNode.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    return {row.id: row for row in rows}


def _find_colliding_active_sibling(
    db: Session,
    ctx: AuthContext,
    parent_id: int | None,
    candidate_name: str,
    *,
    exclude_node_id: int | None = None,
) -> WorkspaceNode | None:
    parent_key = 0 if parent_id is None else parent_id
    predicates: list[Any] = [
        WorkspaceNode.user_id == ctx.actor_user.id,
        WorkspaceNode.parent_key == parent_key,
        WorkspaceNode.active_flag == 1,
        WorkspaceNode.name == candidate_name,
    ]
    if exclude_node_id is not None:
        predicates.append(WorkspaceNode.id != exclude_node_id)
    return db.execute(select(WorkspaceNode).where(*predicates)).scalar_one_or_none()


def _find_unique_active_name(
    db: Session,
    ctx: AuthContext,
    parent_id: int | None,
    desired_name: str,
    node_type: str,
    *,
    prefer_copy_suffix: bool = False,
    include_desired: bool = True,
    exclude_node_id: int | None = None,
    local_existing: Iterable[str] = (),
) -> str:
    existing_lower = {name.lower() for name in local_existing}
    for candidate in iter_unique_name_candidates(
        desired_name,
        node_type,
        prefer_copy_suffix=prefer_copy_suffix,
        include_desired=include_desired,
    ):
        if candidate.lower() in existing_lower:
            continue
        if (
            _find_colliding_active_sibling(
                db,
                ctx,
                parent_id,
                candidate,
                exclude_node_id=exclude_node_id,
            )
            is None
        ):
            return candidate
    raise AssertionError("unreachable")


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


def _visible_problem_predicates(ctx: AuthContext) -> list[Any]:
    if ctx.is_super_admin:
        if ctx.is_acting_org and ctx.effective_org_id is not None:
            return [
                or_(
                    Problem.visibility == "platform_public",
                    Problem.origin_org_id == ctx.effective_org_id,
                )
            ]
        return []

    role = ctx.actor_user.role
    if role == Role.STUDENT:
        if ctx.effective_org_id is None:
            return [Problem.status == "published", Problem.visibility == "platform_public"]
        return [
            Problem.status == "published",
            or_(
                Problem.visibility == "platform_public",
                and_(
                    Problem.visibility == "org_only",
                    Problem.origin_org_id == ctx.effective_org_id,
                ),
            ),
        ]

    clauses: list[Any] = [
        and_(Problem.visibility == "platform_public", Problem.status == "published")
    ]
    if ctx.effective_org_id is not None:
        if role == Role.ORG_ADMIN:
            clauses.append(
                and_(
                    Problem.visibility != "platform_public",
                    Problem.origin_org_id == ctx.effective_org_id,
                )
            )
        else:
            clauses.append(
                and_(
                    Problem.origin_org_id == ctx.effective_org_id,
                    or_(
                        Problem.visibility == "org_only",
                        and_(
                            Problem.visibility == "private",
                            Problem.created_by == ctx.actor_user.id,
                        ),
                    ),
                )
            )
    return [or_(*clauses)]


def _pick_problem_title(
    problem_code: str,
    statements: list[tuple[str, str]],
) -> str:
    if not statements:
        return problem_code
    for preferred in ("zh", "zh-cn", "en"):
        for lang, title in statements:
            if lang.lower() == preferred:
                return title
    return statements[0][1]


def _load_visible_problem_meta(
    db: Session,
    ctx: AuthContext,
    problem_ids: set[int],
) -> dict[int, tuple[str, str]]:
    if not problem_ids:
        return {}
    problem_rows = db.execute(
        select(Problem.id, Problem.problem_code).where(
            Problem.id.in_(problem_ids),
            *_visible_problem_predicates(ctx),
        )
    ).all()
    visible_codes = {int(pid): str(code) for pid, code in problem_rows}
    if not visible_codes:
        return {}

    statement_rows = db.execute(
        select(
            ProblemStatement.problem_id,
            ProblemStatement.lang,
            ProblemStatement.title,
        )
        .where(ProblemStatement.problem_id.in_(visible_codes.keys()))
        .order_by(ProblemStatement.id.asc())
    ).all()

    statements_by_problem: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for problem_id, lang, title in statement_rows:
        statements_by_problem[int(problem_id)].append((str(lang), str(title)))

    return {
        pid: (code, _pick_problem_title(code, statements_by_problem.get(pid, [])))
        for pid, code in visible_codes.items()
    }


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
    if payload.parent_id is not None:
        _lock_nodes_by_ids(db, ctx, [payload.parent_id])
    nodes = _load_user_nodes(db, ctx)
    active_by_id, parent_by_id, _children = _active_parent_maps(nodes)
    _assert_active_parent_folder(active_by_id, payload.parent_id)

    colliding = _find_colliding_active_sibling(db, ctx, payload.parent_id, name)
    if colliding is not None:
        if payload.idempotent and colliding.node_type == "folder":
            paths = _compute_paths(nodes)
            return (
                _node_to_response(
                    colliding,
                    path=paths.get(colliding.id, colliding.name),
                    problem_meta={},
                ),
                False,
            )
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
    if payload.parent_id is not None:
        _lock_nodes_by_ids(db, ctx, [payload.parent_id])
    nodes = _load_user_nodes(db, ctx)
    active_by_id, _parent_by_id, _children = _active_parent_maps(nodes)
    _assert_active_parent_folder(active_by_id, payload.parent_id)
    _assert_file_quotas(nodes, added_files=1, delta_bytes=size_bytes)

    if _find_colliding_active_sibling(db, ctx, payload.parent_id, name) is not None:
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
    problem_id = problem.id
    problem_code = problem.problem_code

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
            requested_name = build_problem_solution_filename(problem_code, target_language)
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    _lock_user_workspace(db, ctx.actor_user.id)
    nodes = _load_user_nodes(db, ctx)

    if not payload.create_new and payload.content is None:
        for existing in nodes:
            if (
                existing.deleted_at is None
                and existing.node_type == "file"
                and existing.problem_id == problem_id
                and existing.language == target_language
            ):
                content_row = db.get(WorkspaceFileContent, existing.id)
                if content_row is not None:
                    return _build_file_detail(db, ctx, existing, content_row, all_nodes=nodes), False

    _assert_file_quotas(nodes, added_files=1, delta_bytes=size_bytes)

    problems_folder = _find_colliding_active_sibling(db, ctx, None, PROBLEMS_FOLDER_NAME)
    if problems_folder is not None and problems_folder.node_type != "folder":
        raise ApiError(
            409,
            "WORKSPACE_NAME_CONFLICT",
            f"An item named '{PROBLEMS_FOLDER_NAME}' already exists at workspace root",
        )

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
    final_name = _find_unique_active_name(
        db,
        ctx,
        problems_folder.id,
        requested_name,
        "file",
        local_existing=sibling_names,
    )

    node = WorkspaceNode(
        org_id=ctx.actor_user.org_id,
        user_id=ctx.actor_user.id,
        parent_id=problems_folder.id,
        node_type="file",
        name=final_name,
        language=target_language,
        problem_id=problem_id,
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
    locked_map = _lock_nodes_by_ids(db, ctx, [node_id])
    node = locked_map.get(node_id)
    if node is None or node.node_type != "file" or node.deleted_at is not None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file not found")
    nodes = _load_user_nodes(db, ctx)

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
    lock_ids: list[int | None] = [node_id]
    if "parent_id" in fields and payload.parent_id is not None:
        lock_ids.append(payload.parent_id)
    locked_map = _lock_nodes_by_ids(db, ctx, lock_ids)
    nodes = _load_user_nodes(db, ctx)
    active_by_id, parent_by_id, children_by_parent = _active_parent_maps(nodes)
    node = locked_map.get(node_id)
    if node is None or node.deleted_at is not None or node_id not in active_by_id:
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

    if (
        _find_colliding_active_sibling(
            db,
            ctx,
            next_parent_id,
            next_name,
            exclude_node_id=node.id,
        )
        is not None
    ):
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


def _duplicate_file_locked(
    db: Session,
    ctx: AuthContext,
    nodes: list[WorkspaceNode],
    active_by_id: dict[int, WorkspaceNode],
    source: WorkspaceNode,
    payload: WorkspaceFileDuplicateRequest | WorkspaceNodeDuplicateRequest,
) -> WorkspaceFileDetailResponse:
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
            if _find_colliding_active_sibling(db, ctx, target_parent_id, final_name) is not None:
                raise ApiError(
                    409,
                    "WORKSPACE_NAME_CONFLICT",
                    f"An item named '{final_name}' already exists in this folder",
                )
        else:
            final_name = _find_unique_active_name(
                db,
                ctx,
                target_parent_id,
                source.name,
                "file",
                prefer_copy_suffix=True,
                local_existing=sibling_names,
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


def _duplicate_folder_locked(
    db: Session,
    ctx: AuthContext,
    nodes: list[WorkspaceNode],
    active_by_id: dict[int, WorkspaceNode],
    parent_by_id: dict[int, int | None],
    children_by_parent: dict[int | None, list[tuple[int, str]]],
    source: WorkspaceNode,
    payload: WorkspaceNodeDuplicateRequest,
) -> WorkspaceNodeDuplicateResponse:
    if payload.language is not None:
        raise ApiError(422, "FOLDER_LANGUAGE_NOT_ALLOWED", "Folders cannot have a language")
    if payload.content is not None:
        raise ApiError(422, "FOLDER_CONTENT_NOT_ALLOWED", "Folders cannot have file content")

    target_parent_id = (
        payload.parent_id
        if "parent_id" in payload.model_fields_set
        else source.parent_id
    )
    _assert_active_parent_folder(active_by_id, target_parent_id)

    if target_parent_id == source.id or is_descendant(target_parent_id, source.id, parent_by_id):
        raise ApiError(
            422,
            "WORKSPACE_CYCLE_DETECTED",
            "Cannot duplicate a folder into itself or one of its descendants",
        )

    try:
        target_parent_depth = compute_folder_depth(target_parent_id, parent_by_id)
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    subtree_height = compute_subtree_folder_height(source.id, children_by_parent)
    if target_parent_depth + subtree_height > MAX_FOLDER_DEPTH:
        raise ApiError(
            422,
            "WORKSPACE_MAX_DEPTH_EXCEEDED",
            f"Duplicating this folder would exceed maximum folder depth of {MAX_FOLDER_DEPTH}",
        )

    sibling_names = _active_sibling_names(nodes, target_parent_id)
    try:
        if payload.name is not None:
            final_name = validate_node_name(payload.name, "folder")
            if _find_colliding_active_sibling(db, ctx, target_parent_id, final_name) is not None:
                raise ApiError(
                    409,
                    "WORKSPACE_NAME_CONFLICT",
                    f"An item named '{final_name}' already exists in this folder",
                )
        else:
            final_name = _find_unique_active_name(
                db,
                ctx,
                target_parent_id,
                source.name,
                "folder",
                prefer_copy_suffix=True,
                local_existing=sibling_names,
            )
    except WorkspaceValidationError as exc:
        raise _raise_validation_error(exc) from exc

    levels: list[list[WorkspaceNode]] = [[source]]
    seen_ids: set[int] = {source.id}
    while True:
        next_level: list[WorkspaceNode] = []
        for parent_node in levels[-1]:
            if parent_node.node_type != "folder":
                continue
            for child_id, _child_type in children_by_parent.get(parent_node.id, ()):
                if child_id in seen_ids:
                    continue
                child_node = active_by_id.get(child_id)
                if child_node is not None:
                    seen_ids.add(child_id)
                    next_level.append(child_node)
        if not next_level:
            break
        levels.append(next_level)

    subtree_nodes = [item for level in levels for item in level]
    locked_subtree = _lock_nodes_by_ids(
        db,
        ctx,
        [item.id for item in subtree_nodes] + [target_parent_id],
    )
    if target_parent_id is not None:
        locked_parent = locked_subtree.get(target_parent_id)
        if (
            locked_parent is None
            or locked_parent.deleted_at is not None
            or locked_parent.node_type != "folder"
        ):
            raise ApiError(404, "WORKSPACE_PARENT_NOT_FOUND", "Parent folder not found")
    for item in subtree_nodes:
        locked_item = locked_subtree.get(item.id)
        if locked_item is None or locked_item.deleted_at is not None:
            raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace node not found")

    source_file_ids = [item.id for item in subtree_nodes if item.node_type == "file"]
    content_by_node_id: dict[int, WorkspaceFileContent] = {}
    if source_file_ids:
        content_rows = (
            db.execute(
                select(WorkspaceFileContent).where(
                    WorkspaceFileContent.node_id.in_(source_file_ids)
                )
            )
            .scalars()
            .all()
        )
        content_by_node_id = {row.node_id: row for row in content_rows}
        if len(content_by_node_id) != len(source_file_ids):
            raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file content not found")

    added_bytes = sum(content_by_node_id[fid].size_bytes for fid in source_file_ids)
    _assert_file_quotas(nodes, added_files=len(source_file_ids), delta_bytes=added_bytes)

    now = utc_now()
    id_map: dict[int, int] = {}
    created_nodes: list[WorkspaceNode] = []
    created_contents: list[WorkspaceFileContent] = []
    try:
        for level in levels:
            level_pairs: list[tuple[WorkspaceNode, WorkspaceNode]] = []
            for orig in level:
                new_parent_id = (
                    target_parent_id
                    if orig.id == source.id
                    else id_map[orig.parent_id]  # type: ignore[index]
                )
                new_name = final_name if orig.id == source.id else orig.name
                orig_content = (
                    content_by_node_id[orig.id] if orig.node_type == "file" else None
                )
                cloned = WorkspaceNode(
                    org_id=ctx.actor_user.org_id,
                    user_id=ctx.actor_user.id,
                    parent_id=new_parent_id,
                    node_type=orig.node_type,
                    name=new_name,
                    language=orig.language,
                    problem_id=orig.problem_id,
                    version=1,
                    size_bytes=orig_content.size_bytes if orig_content is not None else 0,
                    deleted_at=None,
                    created_at=now,
                    updated_at=now,
                )
                db.add(cloned)
                level_pairs.append((orig, cloned))
            db.flush()
            for orig, cloned in level_pairs:
                id_map[orig.id] = cloned.id
                created_nodes.append(cloned)
                if orig.node_type == "file":
                    orig_content = content_by_node_id[orig.id]
                    created_contents.append(
                        WorkspaceFileContent(
                            node_id=cloned.id,
                            content=orig_content.content,
                            size_bytes=orig_content.size_bytes,
                            sha256=orig_content.sha256,
                            updated_at=now,
                        )
                    )
        if created_contents:
            db.add_all(created_contents)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "WORKSPACE_NAME_CONFLICT",
            f"An item named '{final_name}' already exists in this folder",
        ) from exc

    root_clone = created_nodes[0]
    db.refresh(root_clone)
    nodes.extend(created_nodes)
    paths = _compute_paths(nodes)
    return WorkspaceNodeDuplicateResponse(
        node=_node_to_response(root_clone, path=paths[root_clone.id], problem_meta={}),
        created_ids=[item.id for item in created_nodes],
        file=None,
    )


def duplicate_file(
    db: Session,
    ctx: AuthContext,
    node_id: int,
    payload: WorkspaceFileDuplicateRequest,
) -> WorkspaceFileDetailResponse:
    _lock_user_workspace(db, ctx.actor_user.id)
    lock_ids: list[int | None] = [node_id]
    if "parent_id" in payload.model_fields_set and payload.parent_id is not None:
        lock_ids.append(payload.parent_id)
    locked_map = _lock_nodes_by_ids(db, ctx, lock_ids)
    nodes = _load_user_nodes(db, ctx)
    active_by_id, _parent_by_id, _children = _active_parent_maps(nodes)
    source = locked_map.get(node_id)
    if source is None or source.deleted_at is not None or source.node_type != "file":
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace file not found")
    return _duplicate_file_locked(db, ctx, nodes, active_by_id, source, payload)


def duplicate_node(
    db: Session,
    ctx: AuthContext,
    node_id: int,
    payload: WorkspaceNodeDuplicateRequest,
) -> WorkspaceNodeDuplicateResponse:
    _lock_user_workspace(db, ctx.actor_user.id)
    lock_ids: list[int | None] = [node_id]
    if "parent_id" in payload.model_fields_set and payload.parent_id is not None:
        lock_ids.append(payload.parent_id)
    locked_map = _lock_nodes_by_ids(db, ctx, lock_ids)
    nodes = _load_user_nodes(db, ctx)
    active_by_id, parent_by_id, children_by_parent = _active_parent_maps(nodes)
    source = locked_map.get(node_id)
    if source is None or source.deleted_at is not None or node_id not in active_by_id:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace node not found")

    if source.node_type == "file":
        detail = _duplicate_file_locked(db, ctx, nodes, active_by_id, source, payload)
        return WorkspaceNodeDuplicateResponse(
            node=detail.node,
            created_ids=[detail.node.id],
            file=detail,
        )

    return _duplicate_folder_locked(
        db,
        ctx,
        nodes,
        active_by_id,
        parent_by_id,
        children_by_parent,
        source,
        payload,
    )


def soft_delete_node(
    db: Session,
    ctx: AuthContext,
    node_id: int,
) -> WorkspaceSoftDeleteResponse:
    _lock_user_workspace(db, ctx.actor_user.id)
    locked_target = _lock_nodes_by_ids(db, ctx, [node_id]).get(node_id)
    if locked_target is None or locked_target.deleted_at is not None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace node not found")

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

    locked_map = _lock_nodes_by_ids(db, ctx, to_delete)
    active_to_delete = [
        nid for nid in to_delete if nid in locked_map and locked_map[nid].deleted_at is None
    ]
    if node_id not in active_to_delete:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace node not found")

    now = utc_now()
    db.execute(
        update(WorkspaceNode)
        .where(
            WorkspaceNode.id.in_(active_to_delete),
            *_owner_predicates(ctx),
            WorkspaceNode.deleted_at.is_(None),
        )
        .values(deleted_at=now, updated_at=now)
    )
    db.commit()
    return WorkspaceSoftDeleteResponse(deleted_ids=active_to_delete, deleted_at=now)


def restore_node(
    db: Session,
    ctx: AuthContext,
    node_id: int,
    payload: WorkspaceNodeRestoreRequest,
) -> WorkspaceNodeRestoreResponse:
    _lock_user_workspace(db, ctx.actor_user.id)
    lock_ids: list[int | None] = [node_id]
    if "parent_id" in payload.model_fields_set and payload.parent_id is not None:
        lock_ids.append(payload.parent_id)
    locked_initial = _lock_nodes_by_ids(db, ctx, lock_ids)
    target_initial = locked_initial.get(node_id)
    if target_initial is None or target_initial.deleted_at is None:
        raise ApiError(404, "WORKSPACE_TRASH_NODE_NOT_FOUND", "Deleted workspace item not found")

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

    target_node_type = target.node_type
    if payload.name is not None:
        try:
            target_name = validate_node_name(payload.name, target_node_type)
            if target_node_type == "file":
                resolve_file_language(target_name, current_language=target.language)
        except WorkspaceValidationError as exc:
            raise _raise_validation_error(exc) from exc
    else:
        target_name = target.name

    sibling_names = _active_sibling_names(nodes, target_parent_id)
    if _find_colliding_active_sibling(db, ctx, target_parent_id, target_name) is not None:
        suggested = _find_unique_active_name(
            db,
            ctx,
            target_parent_id,
            target_name,
            target_node_type,
            include_desired=False,
            local_existing=sibling_names,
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

    if target_node_type == "folder":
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

    locked_restore = _lock_nodes_by_ids(
        db,
        ctx,
        [item.id for item in restore_nodes] + [target_parent_id],
    )
    locked_target = locked_restore.get(node_id)
    if locked_target is None or locked_target.deleted_at is None:
        raise ApiError(404, "WORKSPACE_TRASH_NODE_NOT_FOUND", "Deleted workspace item not found")
    if target_parent_id is not None:
        locked_parent = locked_restore.get(target_parent_id)
        if (
            locked_parent is None
            or locked_parent.deleted_at is not None
            or locked_parent.node_type != "folder"
        ):
            raise ApiError(404, "WORKSPACE_PARENT_NOT_FOUND", "Parent folder not found")

    restorable_nodes: list[WorkspaceNode] = []
    for item in restore_nodes:
        locked_item = locked_restore.get(item.id)
        if locked_item is not None and locked_item.deleted_at is not None:
            restorable_nodes.append(locked_item)

    now = utc_now()
    locked_target.parent_id = target_parent_id
    locked_target.name = target_name
    if target_node_type == "file":
        locked_target.language = resolve_file_language(
            target_name, current_language=locked_target.language
        )
    for item in restorable_nodes:
        item.deleted_at = None
        item.updated_at = now

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        suggested = _find_unique_active_name(
            db,
            ctx,
            target_parent_id,
            target_name,
            target_node_type,
            include_desired=False,
        )
        raise ApiError(
            409,
            "WORKSPACE_RESTORE_NAME_CONFLICT",
            f"Could not restore '{target_name}' due to an active name conflict",
            extra={
                "suggested_name": suggested,
                "target_parent_id": target_parent_id,
                "restored_to_root": restored_to_root,
            },
        ) from exc

    db.refresh(locked_target)
    updated_nodes = _load_user_nodes(db, ctx)
    paths = _compute_paths(updated_nodes)
    problem_ids = {locked_target.problem_id} if locked_target.problem_id is not None else set()
    problem_meta = _load_visible_problem_meta(db, ctx, problem_ids)
    return WorkspaceNodeRestoreResponse(
        restored_ids=[item.id for item in restorable_nodes],
        restored_to_root=restored_to_root,
        node=_node_to_response(
            locked_target,
            path=paths.get(locked_target.id, locked_target.name),
            problem_meta=problem_meta,
        ),
    )


def purge_node(
    db: Session,
    ctx: AuthContext,
    node_id: int,
) -> WorkspaceNodePurgeResponse:
    _lock_user_workspace(db, ctx.actor_user.id)
    locked_target = _lock_nodes_by_ids(db, ctx, [node_id]).get(node_id)
    if locked_target is None:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace node not found")
    if locked_target.deleted_at is None:
        raise ApiError(
            409,
            "WORKSPACE_NOT_IN_TRASH",
            "Move the item to Trash before permanently purging it",
        )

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

    locked_map = _lock_nodes_by_ids(db, ctx, to_purge)
    if node_id not in locked_map:
        raise ApiError(404, "WORKSPACE_NODE_NOT_FOUND", "Workspace node not found")
    if locked_map[node_id].deleted_at is None:
        raise ApiError(
            409,
            "WORKSPACE_NOT_IN_TRASH",
            "Move the item to Trash before permanently purging it",
        )
    purgable_ids: list[int] = []
    for nid in to_purge:
        locked_item = locked_map.get(nid)
        if locked_item is None:
            continue
        if locked_item.deleted_at is None:
            raise ApiError(
                409,
                "WORKSPACE_NOT_IN_TRASH",
                "Cannot purge folder containing active items",
            )
        purgable_ids.append(nid)

    db.execute(
        update(WorkspaceNode)
        .where(
            WorkspaceNode.id.in_(purgable_ids),
            *_owner_predicates(ctx),
            WorkspaceNode.deleted_at.is_not(None),
        )
        .values(parent_id=None)
    )
    db.execute(
        delete(WorkspaceNode).where(
            WorkspaceNode.id.in_(purgable_ids),
            *_owner_predicates(ctx),
            WorkspaceNode.deleted_at.is_not(None),
        )
    )
    db.commit()
    return WorkspaceNodePurgeResponse(purged_ids=purgable_ids)
