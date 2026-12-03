"""Add S4 submissions, submission_details, and user_problem_status tables.

Revision ID: 20261203_0008
Revises: 20261203_0007
Create Date: 2026-12-03 22:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261203_0008"
down_revision: str | Sequence[str] | None = "20261203_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "submissions",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("judge_job_id", mysql.CHAR(length=36), nullable=False),
        sa.Column(
            "context_type",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'practice'"),
        ),
        sa.Column("context_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("language", sa.String(length=32), nullable=False),
        sa.Column("bundle_id", sa.String(length=64), nullable=False),
        sa.Column("bundle_version", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("verdict", sa.String(length=16), nullable=True),
        sa.Column("time_ms", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("memory_kb", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("raw_score", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("max_score", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column(
            "passed_cases",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "total_cases",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "is_terminal",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column("finished_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_submissions")),
        sa.UniqueConstraint("judge_job_id", name=op.f("uq_submissions_judge_job_id")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_submissions_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_submissions_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_submissions_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "context_type IN ('practice','contest','upsolving')",
            name=op.f("ck_submissions_context_type_valid"),
        ),
        sa.CheckConstraint(
            "language IN ('cpp17','cpp20','python3','java21','go')",
            name=op.f("ck_submissions_language_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('pending','compiling','judging','finished')",
            name=op.f("ck_submissions_status_valid"),
        ),
        sa.CheckConstraint(
            "verdict IS NULL OR verdict IN ('AC','WA','TLE','MLE','RE','CE','OLE','SE','PA')",
            name=op.f("ck_submissions_verdict_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_submissions_org_id_created_at",
        "submissions",
        ["org_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_submissions_context_problem_user_created",
        "submissions",
        ["context_type", "context_id", "problem_id", "user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_submissions_user_id_problem_id_verdict_created_at",
        "submissions",
        ["user_id", "problem_id", "verdict", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_submissions_org_id_user_id_created_at",
        "submissions",
        ["org_id", "user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "submission_details",
        sa.Column("submission_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("source_code", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("compile_output", sa.Text(), nullable=True),
        sa.Column("case_results_json", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("submission_id", name=op.f("pk_submission_details")),
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["submissions.id"],
            name=op.f("fk_submission_details_submission_id_submissions"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )

    op.create_table(
        "user_problem_status",
        sa.Column("user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("first_ac_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column(
            "attempt_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("user_id", "problem_id", name=op.f("pk_user_problem_status")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_problem_status_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_user_problem_status_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_user_problem_status_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('attempted','ac')",
            name=op.f("ck_user_problem_status_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_user_problem_status_org_id_user_id_status",
        "user_problem_status",
        ["org_id", "user_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_user_problem_status_org_id_user_id_status",
        table_name="user_problem_status",
    )
    op.drop_table("user_problem_status")

    op.drop_table("submission_details")

    op.drop_index(
        "ix_submissions_org_id_user_id_created_at",
        table_name="submissions",
    )
    op.drop_index(
        "ix_submissions_user_id_problem_id_verdict_created_at",
        table_name="submissions",
    )
    op.drop_index(
        "ix_submissions_context_problem_user_created",
        table_name="submissions",
    )
    op.drop_index(
        "ix_submissions_org_id_created_at",
        table_name="submissions",
    )
    op.drop_table("submissions")
