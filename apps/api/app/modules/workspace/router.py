from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.db import get_db
from app.modules.auth.rbac import get_auth_context
from app.modules.auth.types import AuthContext
from app.modules.contests.exam import enforce_workspace_not_exam_locked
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
    WorkspaceSoftDeleteResponse,
    WorkspaceTreeResponse,
)
from app.modules.workspace.service import (
    create_file,
    create_folder,
    duplicate_file,
    duplicate_node,
    ensure_problem_file,
    get_file_detail,
    get_workspace_tree,
    patch_node,
    purge_node,
    restore_node,
    save_file_content,
    soft_delete_node,
)


def require_workspace_unlocked(
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> None:
    enforce_workspace_not_exam_locked(db, ctx, now_utc=now_utc)


router = APIRouter(
    prefix="/api/v1/workspace",
    tags=["workspace"],
    dependencies=[Depends(require_workspace_unlocked)],
)


@router.get("/tree", response_model=WorkspaceTreeResponse)
def workspace_tree(
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceTreeResponse:
    return get_workspace_tree(db, ctx)


@router.post(
    "/folders",
    response_model=WorkspaceNodeResponse,
    status_code=status.HTTP_201_CREATED,
)
def workspace_create_folder(
    payload: WorkspaceFolderCreateRequest,
    response: Response,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceNodeResponse:
    folder, created = create_folder(db, ctx, payload)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return folder


@router.post(
    "/files",
    response_model=WorkspaceFileDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def workspace_create_file(
    payload: WorkspaceFileCreateRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceFileDetailResponse:
    return create_file(db, ctx, payload)


@router.post(
    "/problems/{id_or_code}/ensure-file",
    response_model=WorkspaceFileDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def workspace_ensure_problem_file(
    id_or_code: str,
    response: Response,
    payload: WorkspaceEnsureProblemFileRequest | None = None,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceFileDetailResponse:
    detail, created = ensure_problem_file(
        db,
        ctx,
        id_or_code,
        payload or WorkspaceEnsureProblemFileRequest(),
    )
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return detail


@router.get("/files/{node_id}", response_model=WorkspaceFileDetailResponse)
def workspace_get_file(
    node_id: int,
    include_trash: bool = Query(default=False),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceFileDetailResponse:
    return get_file_detail(db, ctx, node_id, include_trash=include_trash)


@router.put("/files/{node_id}", response_model=WorkspaceFileDetailResponse)
def workspace_save_file(
    node_id: int,
    payload: WorkspaceFileSaveRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceFileDetailResponse:
    return save_file_content(db, ctx, node_id, payload)


@router.post(
    "/files/{node_id}/duplicate",
    response_model=WorkspaceFileDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def workspace_duplicate_file(
    node_id: int,
    payload: WorkspaceFileDuplicateRequest | None = None,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceFileDetailResponse:
    return duplicate_file(db, ctx, node_id, payload or WorkspaceFileDuplicateRequest())


@router.post(
    "/nodes/{node_id}/duplicate",
    response_model=WorkspaceNodeDuplicateResponse,
    status_code=status.HTTP_201_CREATED,
)
def workspace_duplicate_node(
    node_id: int,
    payload: WorkspaceNodeDuplicateRequest | None = None,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceNodeDuplicateResponse:
    return duplicate_node(db, ctx, node_id, payload or WorkspaceNodeDuplicateRequest())


@router.patch("/nodes/{node_id}", response_model=WorkspaceNodeResponse)
def workspace_patch_node(
    node_id: int,
    payload: WorkspaceNodePatchRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceNodeResponse:
    return patch_node(db, ctx, node_id, payload)


@router.delete("/nodes/{node_id}", response_model=WorkspaceSoftDeleteResponse)
def workspace_soft_delete_node(
    node_id: int,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceSoftDeleteResponse:
    return soft_delete_node(db, ctx, node_id)


@router.post("/nodes/{node_id}/restore", response_model=WorkspaceNodeRestoreResponse)
def workspace_restore_node(
    node_id: int,
    payload: WorkspaceNodeRestoreRequest | None = None,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceNodeRestoreResponse:
    return restore_node(db, ctx, node_id, payload or WorkspaceNodeRestoreRequest())


@router.delete("/nodes/{node_id}/purge", response_model=WorkspaceNodePurgeResponse)
def workspace_purge_node(
    node_id: int,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> WorkspaceNodePurgeResponse:
    return purge_node(db, ctx, node_id)
