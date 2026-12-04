"""Add S6 audit_logs, org_exports, and organization judge fairness quota columns.

Revision ID: 20261204_0011
Revises: 20261204_0010
Create Date: 2026-12-04 12:30:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261204_0011"
down_revision: str | Sequence[str] | None = "20261204_0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("max_concurrent_submissions", mysql.INTEGER(unsigned=True), nullable=True),
    )
    op.add_column(
        "organizations",
        sa.Column("max_low_inflight", mysql.INTEGER(unsigned=True), nullable=True),
    )
    op.execute(
        "UPDATE organizations SET max_concurrent_submissions = 30 "
        "WHERE max_concurrent_submissions IS NULL"
    )
    op.execute(
        "UPDATE organizations SET max_low_inflight = 2 WHERE max_low_inflight IS NULL"
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("actor_user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("actor_role", sa.String(length=32), nullable=False),
        sa.Column("acting_org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=64), nullable=True),
        sa.Column("target_id", sa.String(length=128), nullable=True),
        sa.Column("summary_json", sa.JSON(), nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_logs")),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_audit_logs_actor_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["acting_org_id"],
            ["organizations.id"],
            name=op.f("fk_audit_logs_acting_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_audit_logs_acting_org_id_created_at",
        "audit_logs",
        ["acting_org_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_audit_logs_actor_user_id_created_at",
        "audit_logs",
        ["actor_user_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_audit_logs_action_created_at",
        "audit_logs",
        ["action", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_audit_logs_target_type_target_id",
        "audit_logs",
        ["target_type", "target_id"],
        unique=False,
    )

    op.create_table(
        "org_exports",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", mysql.CHAR(length=36), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("requested_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'queued'"),
        ),
        sa.Column("file_rel_path", sa.String(length=255), nullable=True),
        sa.Column("size_bytes", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("sha256", mysql.CHAR(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("expires_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("started_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("finished_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_org_exports")),
        sa.UniqueConstraint("public_id", name=op.f("uq_org_exports_public_id")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_org_exports_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_org_exports_requested_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('queued','running','ready','failed','expired')",
            name=op.f("ck_org_exports_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_org_exports_org_id_created_at",
        "org_exports",
        ["org_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_org_exports_status_expires_at",
        "org_exports",
        ["status", "expires_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_org_exports_status_expires_at", table_name="org_exports")
    op.drop_index("ix_org_exports_org_id_created_at", table_name="org_exports")
    op.drop_table("org_exports")

    op.drop_index("ix_audit_logs_target_type_target_id", table_name="audit_logs")
    op.drop_index("ix_audit_logs_action_created_at", table_name="audit_logs")
    op.drop_index("ix_audit_logs_actor_user_id_created_at", table_name="audit_logs")
    op.drop_index("ix_audit_logs_acting_org_id_created_at", table_name="audit_logs")
    op.drop_table("audit_logs")

    op.drop_column("organizations", "max_low_inflight")
    op.drop_column("organizations", "max_concurrent_submissions")
