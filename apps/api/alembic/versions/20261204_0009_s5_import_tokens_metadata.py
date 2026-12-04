"""Add S5 import_api_tokens table and bilingual/verification metadata columns.

Revision ID: 20261204_0009
Revises: 20261203_0008
Create Date: 2026-12-04 08:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261204_0009"
down_revision: str | Sequence[str] | None = "20261203_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "import_api_tokens",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("created_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("token_prefix", sa.String(length=16), nullable=False),
        sa.Column("token_hash", mysql.CHAR(length=64), nullable=False),
        sa.Column(
            "scope",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'problems:import'"),
        ),
        sa.Column("default_visibility", sa.String(length=32), nullable=False),
        sa.Column("expires_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("last_used_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("revoked_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("revoked_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_import_api_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_import_api_tokens_token_hash")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_import_api_tokens_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_import_api_tokens_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["revoked_by"],
            ["users.id"],
            name=op.f("fk_import_api_tokens_revoked_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "scope = 'problems:import'",
            name=op.f("ck_import_api_tokens_scope_valid"),
        ),
        sa.CheckConstraint(
            "default_visibility IN ('platform_public','org_only','private')",
            name=op.f("ck_import_api_tokens_default_visibility_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_import_api_tokens_org_id_revoked_at",
        "import_api_tokens",
        ["org_id", "revoked_at"],
        unique=False,
    )
    op.create_index(
        "ix_import_api_tokens_created_by",
        "import_api_tokens",
        ["created_by"],
        unique=False,
    )

    op.add_column(
        "problem_statements",
        sa.Column(
            "is_original",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "problem_statements",
        sa.Column(
            "is_stale",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "problem_statements",
        sa.Column("translation_source", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "problem_statements",
        sa.Column("translated_by", mysql.BIGINT(unsigned=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_problem_statements_translation_source_valid"),
        "problem_statements",
        "translation_source IS NULL OR translation_source IN ('ai_deepseek','manual')",
    )
    op.create_foreign_key(
        op.f("fk_problem_statements_translated_by_users"),
        "problem_statements",
        "users",
        ["translated_by"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.execute(
        sa.text(
            """
            UPDATE problem_statements ps
            INNER JOIN (
                SELECT problem_id, MIN(id) AS min_id
                FROM problem_statements
                GROUP BY problem_id
            ) first_stmt ON ps.id = first_stmt.min_id
            SET ps.is_original = TRUE
            """
        )
    )

    op.add_column(
        "test_bundles",
        sa.Column("verified_by", mysql.BIGINT(unsigned=True), nullable=True),
    )
    op.add_column(
        "test_bundles",
        sa.Column("verified_at", mysql.DATETIME(fsp=3), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_test_bundles_verified_by_users"),
        "test_bundles",
        "users",
        ["verified_by"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_test_bundles_verified_by_users"),
        "test_bundles",
        type_="foreignkey",
    )
    op.drop_column("test_bundles", "verified_at")
    op.drop_column("test_bundles", "verified_by")

    op.drop_constraint(
        op.f("fk_problem_statements_translated_by_users"),
        "problem_statements",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("ck_problem_statements_translation_source_valid"),
        "problem_statements",
        type_="check",
    )
    op.drop_column("problem_statements", "translated_by")
    op.drop_column("problem_statements", "translation_source")
    op.drop_column("problem_statements", "is_stale")
    op.drop_column("problem_statements", "is_original")

    op.drop_index("ix_import_api_tokens_created_by", table_name="import_api_tokens")
    op.drop_index("ix_import_api_tokens_org_id_revoked_at", table_name="import_api_tokens")
    op.drop_table("import_api_tokens")
