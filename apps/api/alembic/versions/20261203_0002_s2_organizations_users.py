"""Add S2 organizations and users tables with tenancy CHECK constraints.

Revision ID: 20261203_0002
Revises: 20261203_0001
Create Date: 2026-12-03 09:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261203_0002"
down_revision: str | Sequence[str] | None = "20261203_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column(
            "timezone",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'Asia/Shanghai'"),
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column("max_students", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("max_teachers", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("max_classes", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("max_storage_bytes", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("max_daily_judge_submissions", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column(
            "storage_used_bytes",
            mysql.BIGINT(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizations")),
        sa.UniqueConstraint("slug", name=op.f("uq_organizations_slug")),
        sa.CheckConstraint(
            "status IN ('active','suspended','archived')",
            name=op.f("ck_organizations_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )

    op.create_table(
        "users",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column(
            "must_change_password",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("avatar_url", sa.String(length=512), nullable=True),
        sa.Column(
            "preferred_language",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'cpp20'"),
        ),
        sa.Column("bio", sa.String(length=200), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_users_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("username", name=op.f("uq_users_username")),
        sa.CheckConstraint(
            "role IN ('super_admin','org_admin','teacher','student')",
            name=op.f("ck_users_role_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('active','disabled')",
            name=op.f("ck_users_status_valid"),
        ),
        sa.CheckConstraint(
            "(role = 'super_admin' AND org_id IS NULL) OR (role <> 'super_admin' AND org_id IS NOT NULL)",
            name=op.f("ck_users_super_admin_org_scope"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index("ix_users_org_id", "users", ["org_id"], unique=False)
    op.create_index(
        "ix_users_org_id_role_status",
        "users",
        ["org_id", "role", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_users_org_id_role_status", table_name="users")
    op.drop_index("ix_users_org_id", table_name="users")
    op.drop_table("users")
    op.drop_table("organizations")
