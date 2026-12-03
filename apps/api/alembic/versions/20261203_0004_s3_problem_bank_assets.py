"""Add S3 Problem Bank, topic tags, test bundles, and media assets tables.

Revision ID: 20261203_0004
Revises: 20261203_0003
Create Date: 2026-12-03 13:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261203_0004"
down_revision: str | Sequence[str] | None = "20261203_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "problems",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("problem_code", sa.String(length=32), nullable=False),
        sa.Column("visibility", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'draft'"),
        ),
        sa.Column("origin_org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("created_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("source_platform", sa.String(length=32), nullable=True),
        sa.Column("external_id", sa.String(length=128), nullable=True),
        sa.Column("source_url", sa.String(length=512), nullable=True),
        sa.Column("source_difficulty", sa.String(length=64), nullable=True),
        sa.Column(
            "difficulty",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'medium'"),
        ),
        sa.Column("contest_series", sa.String(length=64), nullable=True),
        sa.Column("contest_year", mysql.SMALLINT(unsigned=True), nullable=True),
        sa.Column(
            "time_limit_ms",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("1000"),
        ),
        sa.Column(
            "memory_limit_kb",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("262144"),
        ),
        sa.Column(
            "strict_limits",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("language_limit_overrides_json", sa.JSON(), nullable=True),
        sa.Column("active_test_bundle_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "submission_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "accepted_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "dedup_scope_org_id",
            mysql.BIGINT(unsigned=True),
            sa.Computed(
                "IF(visibility = 'platform_public', 0, COALESCE(origin_org_id, 0))",
                persisted=True,
            ),
            nullable=False,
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_problems")),
        sa.UniqueConstraint("problem_code", name=op.f("uq_problems_problem_code")),
        sa.UniqueConstraint(
            "dedup_scope_org_id",
            "source_platform",
            "external_id",
            name=op.f("uq_problems_dedup_scope_org_id_source_platform_external_id"),
        ),
        sa.ForeignKeyConstraint(
            ["origin_org_id"],
            ["organizations.id"],
            name=op.f("fk_problems_origin_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_problems_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "visibility IN ('private','org_only','platform_public')",
            name=op.f("ck_problems_visibility_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('draft','published','archived')",
            name=op.f("ck_problems_status_valid"),
        ),
        sa.CheckConstraint(
            "difficulty IN ('easy','medium','hard')",
            name=op.f("ck_problems_difficulty_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_problems_status_visibility_origin_org_id_difficulty_id",
        "problems",
        ["status", "visibility", "origin_org_id", "difficulty", "id"],
        unique=False,
    )
    op.create_index(
        "ix_problems_contest_series_contest_year",
        "problems",
        ["contest_series", "contest_year"],
        unique=False,
    )
    op.create_index(
        "ix_problems_source_platform_external_id",
        "problems",
        ["source_platform", "external_id"],
        unique=False,
    )
    op.create_index(
        "ix_problems_created_by",
        "problems",
        ["created_by"],
        unique=False,
    )

    op.create_table(
        "problem_statements",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("lang", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description_md", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("input_format_md", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("output_format_md", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("constraints_and_hints_md", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("samples_json", sa.JSON(), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_problem_statements")),
        sa.UniqueConstraint(
            "problem_id",
            "lang",
            name=op.f("uq_problem_statements_problem_id_lang"),
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_problem_statements_problem_id_problems"),
            ondelete="CASCADE",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ft_problem_statements_title",
        "problem_statements",
        ["title"],
        unique=False,
        mysql_prefix="FULLTEXT",
        mysql_with_parser="ngram",
    )

    op.create_table(
        "topic_tags",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("parent_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column(
            "aliases_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("(JSON_ARRAY())"),
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_topic_tags")),
        sa.UniqueConstraint("slug", name=op.f("uq_topic_tags_slug")),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["topic_tags.id"],
            name=op.f("fk_topic_tags_parent_id_topic_tags"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_topic_tags_parent_id_sort_order_id",
        "topic_tags",
        ["parent_id", "sort_order", "id"],
        unique=False,
    )

    op.create_table(
        "problem_topic_tags",
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("tag_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.PrimaryKeyConstraint("problem_id", "tag_id", name=op.f("pk_problem_topic_tags")),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_problem_topic_tags_problem_id_problems"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tag_id"],
            ["topic_tags.id"],
            name=op.f("fk_problem_topic_tags_tag_id_topic_tags"),
            ondelete="CASCADE",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_problem_topic_tags_tag_id_problem_id",
        "problem_topic_tags",
        ["tag_id", "problem_id"],
        unique=False,
    )

    op.create_table(
        "test_bundles",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("bundle_id", sa.String(length=64), nullable=False),
        sa.Column("version", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("checker_type", sa.String(length=32), nullable=False),
        sa.Column("checker_config_json", sa.JSON(), nullable=True),
        sa.Column("testcase_count", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("total_size_bytes", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("manifest_sha256", mysql.CHAR(length=64), nullable=False),
        sa.Column("storage_path", sa.String(length=512), nullable=False),
        sa.Column("uploaded_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_test_bundles")),
        sa.UniqueConstraint(
            "bundle_id",
            "version",
            name=op.f("uq_test_bundles_bundle_id_version"),
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_test_bundles_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name=op.f("fk_test_bundles_uploaded_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "checker_type IN ('standard','float_tolerance','custom_spj')",
            name=op.f("ck_test_bundles_checker_type_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_test_bundles_problem_id_version",
        "test_bundles",
        ["problem_id", sa.text("version DESC")],
        unique=False,
    )

    op.create_foreign_key(
        op.f("fk_problems_active_test_bundle_id_test_bundles"),
        "problems",
        "test_bundles",
        ["active_test_bundle_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.create_table(
        "media_assets",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", mysql.CHAR(length=36), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("uploaded_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("mime_type", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("sha256", mysql.CHAR(length=64), nullable=False),
        sa.Column("storage_rel_path", sa.String(length=512), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column("attached_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media_assets")),
        sa.UniqueConstraint("public_id", name=op.f("uq_media_assets_public_id")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_media_assets_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name=op.f("fk_media_assets_uploaded_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_media_assets_problem_id_problems"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "status IN ('pending','attached','deleted')",
            name=op.f("ck_media_assets_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_media_assets_status_created_at",
        "media_assets",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_media_assets_problem_id",
        "media_assets",
        ["problem_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_media_assets_problem_id", table_name="media_assets")
    op.drop_index("ix_media_assets_status_created_at", table_name="media_assets")
    op.drop_table("media_assets")

    op.drop_constraint(
        op.f("fk_problems_active_test_bundle_id_test_bundles"),
        "problems",
        type_="foreignkey",
    )
    op.drop_index("ix_test_bundles_problem_id_version", table_name="test_bundles")
    op.drop_table("test_bundles")

    op.drop_index("ix_problem_topic_tags_tag_id_problem_id", table_name="problem_topic_tags")
    op.drop_table("problem_topic_tags")

    op.drop_index("ix_topic_tags_parent_id_sort_order_id", table_name="topic_tags")
    op.drop_table("topic_tags")

    op.drop_index("ft_problem_statements_title", table_name="problem_statements")
    op.drop_table("problem_statements")

    op.drop_index("ix_problems_created_by", table_name="problems")
    op.drop_index("ix_problems_source_platform_external_id", table_name="problems")
    op.drop_index("ix_problems_contest_series_contest_year", table_name="problems")
    op.drop_index(
        "ix_problems_status_visibility_origin_org_id_difficulty_id",
        table_name="problems",
    )
    op.drop_table("problems")
