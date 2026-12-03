from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field


WorkspaceNodeType = Literal["folder", "file"]
WorkspaceLanguage = Literal["cpp17", "cpp20", "python3", "java21", "go"]


class WorkspaceQuotaResponse(BaseModel):
    file_count: int
    active_file_count: int
    trash_file_count: int
    max_files: int
    total_size_bytes: int
    max_total_bytes: int
    max_file_bytes: int
    max_depth: int


class WorkspaceNodeResponse(BaseModel):
    id: int
    parent_id: int | None
    node_type: WorkspaceNodeType
    name: str
    path: str
    language: WorkspaceLanguage | None
    problem_id: int | None
    problem_code: str | None
    problem_title: str | None
    version: int
    size_bytes: int
    deleted_at: dt.datetime | None
    created_at: dt.datetime
    updated_at: dt.datetime


class WorkspaceTreeResponse(BaseModel):
    nodes: list[WorkspaceNodeResponse]
    trash: list[WorkspaceNodeResponse]
    quota: WorkspaceQuotaResponse


class WorkspaceFileDetailResponse(BaseModel):
    node: WorkspaceNodeResponse
    content: str
    version: int
    size_bytes: int
    sha256: str
    updated_at: dt.datetime


class WorkspaceFolderCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    parent_id: int | None = None
    idempotent: bool = False


class WorkspaceFileCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    parent_id: int | None = None
    language: str | None = None
    content: str | None = None
    problem_id: int | None = None


class WorkspaceEnsureProblemFileRequest(BaseModel):
    language: str | None = None
    content: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=128)
    create_new: bool = False


class WorkspaceFileSaveRequest(BaseModel):
    content: str
    expected_version: int = Field(ge=1)
    force_overwrite: bool = False
    language: str | None = None


class WorkspaceNodePatchRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    parent_id: int | None = None
    language: str | None = None
    problem_id: int | None = None


class WorkspaceFileDuplicateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    parent_id: int | None = None
    content: str | None = None
    language: str | None = None


class WorkspaceNodeDuplicateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    parent_id: int | None = None
    content: str | None = None
    language: str | None = None


class WorkspaceNodeDuplicateResponse(BaseModel):
    node: WorkspaceNodeResponse
    created_ids: list[int]
    file: WorkspaceFileDetailResponse | None = None


class WorkspaceSoftDeleteResponse(BaseModel):
    deleted_ids: list[int]
    deleted_at: dt.datetime


class WorkspaceNodeRestoreRequest(BaseModel):
    parent_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=128)
    restore_to_root: bool = False


class WorkspaceNodeRestoreResponse(BaseModel):
    restored_ids: list[int]
    restored_to_root: bool
    node: WorkspaceNodeResponse


class WorkspaceNodePurgeResponse(BaseModel):
    purged_ids: list[int]
