"""Add S4 Coding Workspace metadata and file content tables.

Revision ID: 20261203_0007
Revises: 20261203_0006
Create Date: 2026-12-03 17:30:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261203_0007"
down_revision: str | Sequence[str] | None = "20261203_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workspace_nodes",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("parent_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("node_type", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("language", sa.String(length=32), nullable=True),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "version",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "size_bytes",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("deleted_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column(
            "parent_key",
            mysql.BIGINT(unsigned=True),
            sa.Computed("IFNULL(parent_id, 0)", persisted=True),
            nullable=False,
        ),
        sa.Column(
            "active_flag",
            mysql.TINYINT(unsigned=True),
            sa.Computed("IF(deleted_at IS NULL, 1, NULL)", persisted=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspace_nodes")),
        sa.UniqueConstraint(
            "user_id",
            "parent_key",
            "name",
            "active_flag",
            name="uq_workspace_nodes_active_name",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_workspace_nodes_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_workspace_nodes_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["workspace_nodes.id"],
            name=op.f("fk_workspace_nodes_parent_id_workspace_nodes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_workspace_nodes_problem_id_problems"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "node_type IN ('folder','file')",
            name=op.f("ck_workspace_nodes_node_type_valid"),
        ),
        sa.CheckConstraint(
            "language IS NULL OR language IN ('cpp17','cpp20','python3','java21','go')",
            name=op.f("ck_workspace_nodes_language_valid"),
        ),
        sa.CheckConstraint(
            "(node_type = 'folder' AND language IS NULL) OR (node_type = 'file' AND language IS NOT NULL)",
            name=op.f("ck_workspace_nodes_node_type_language_match"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_workspace_nodes_user_id_deleted_at_parent_key_node_type_name",
        "workspace_nodes",
        ["user_id", "deleted_at", "parent_key", "node_type", "name"],
        unique=False,
    )
    op.create_index(
        "ix_workspace_nodes_user_id_problem_id_deleted_at",
        "workspace_nodes",
        ["user_id", "problem_id", "deleted_at"],
        unique=False,
    )
    op.create_index(
        "ix_workspace_nodes_deleted_at",
        "workspace_nodes",
        ["deleted_at"],
        unique=False,
    )

    op.create_table(
        "workspace_file_contents",
        sa.Column("node_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("content", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("size_bytes", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("sha256", mysql.CHAR(length=64), nullable=False),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("node_id", name=op.f("pk_workspace_file_contents")),
        sa.ForeignKeyConstraint(
            ["node_id"],
            ["workspace_nodes.id"],
            name=op.f("fk_workspace_file_contents_node_id_workspace_nodes"),
            ondelete="CASCADE",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )


def downgrade() -> None:
    op.drop_table("workspace_file_contents")

    op.drop_index("ix_workspace_nodes_deleted_at", table_name="workspace_nodes")
    op.drop_index(
        "ix_workspace_nodes_user_id_problem_id_deleted_at",
        table_name="workspace_nodes",
    )
    op.drop_index(
        "ix_workspace_nodes_user_id_deleted_at_parent_key_node_type_name",
        table_name="workspace_nodes",
    )
    op.drop_table("workspace_nodes")
