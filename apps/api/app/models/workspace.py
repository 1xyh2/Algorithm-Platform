from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.org_user import (
    DATETIME_UTC_MS,
    PK_BIGINT,
    UNSIGNED_BIGINT,
    UNSIGNED_INT,
    Organization,
    User,
    UtcNow3,
    utc_now,
)
from app.models.problem import CHAR_64, MEDIUM_TEXT, MYSQL_TABLE_OPTIONS, Problem

UNSIGNED_TINYINT = SmallInteger().with_variant(mysql.TINYINT(unsigned=True), "mysql")


class WorkspaceNode(Base):
    __tablename__ = "workspace_nodes"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "parent_key",
            "name",
            "active_flag",
            name="uq_workspace_nodes_active_name",
        ),
        CheckConstraint(
            "node_type IN ('folder','file')",
            name="node_type_valid",
        ),
        CheckConstraint(
            "language IS NULL OR language IN ('cpp17','cpp20','python3','java21','go')",
            name="language_valid",
        ),
        CheckConstraint(
            "(node_type = 'folder' AND language IS NULL) OR (node_type = 'file' AND language IS NOT NULL)",
            name="node_type_language_match",
        ),
        Index(
            "ix_workspace_nodes_user_id_deleted_at_parent_key_node_type_name",
            "user_id",
            "deleted_at",
            "parent_key",
            "node_type",
            "name",
        ),
        Index(
            "ix_workspace_nodes_user_id_problem_id_deleted_at",
            "user_id",
            "problem_id",
            "deleted_at",
        ),
        Index("ix_workspace_nodes_deleted_at", "deleted_at"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    parent_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("workspace_nodes.id", ondelete="RESTRICT"),
        nullable=True,
    )
    node_type: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    problem_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="SET NULL"),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    size_bytes: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    deleted_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    parent_key: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        Computed("COALESCE(parent_id, 0)", persisted=True),
        nullable=False,
    )
    active_flag: Mapped[int | None] = mapped_column(
        UNSIGNED_TINYINT,
        Computed("CASE WHEN deleted_at IS NULL THEN 1 ELSE NULL END", persisted=True),
        nullable=True,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=UtcNow3(),
    )

    organization: Mapped[Organization | None] = relationship("Organization")
    user: Mapped[User] = relationship("User")
    parent: Mapped[WorkspaceNode | None] = relationship("WorkspaceNode", remote_side=[id])
    problem: Mapped[Problem | None] = relationship("Problem")
    file_content: Mapped[WorkspaceFileContent | None] = relationship(
        "WorkspaceFileContent",
        back_populates="node",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class WorkspaceFileContent(Base):
    __tablename__ = "workspace_file_contents"
    __table_args__ = (MYSQL_TABLE_OPTIONS,)

    node_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("workspace_nodes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    content: Mapped[str] = mapped_column(MEDIUM_TEXT, nullable=False)
    size_bytes: Mapped[int] = mapped_column(UNSIGNED_INT, nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR_64, nullable=False)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=UtcNow3(),
    )

    node: Mapped[WorkspaceNode] = relationship("WorkspaceNode", back_populates="file_content")
