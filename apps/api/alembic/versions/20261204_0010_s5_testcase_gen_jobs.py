"""Add S5 testcase_gen_jobs table for sandboxed AI test case generation.

Revision ID: 20261204_0010
Revises: 20261204_0009
Create Date: 2026-12-04 10:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261204_0010"
down_revision: str | Sequence[str] | None = "20261204_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "testcase_gen_jobs",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("job_uuid", mysql.CHAR(length=36), nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("triggered_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'queued'"),
        ),
        sa.Column(
            "target_case_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("20"),
        ),
        sa.Column(
            "repair_attempts",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("judge_batch_job_id", sa.String(length=64), nullable=True),
        sa.Column("result_bundle_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("generator_code", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("generator_lang", sa.String(length=32), nullable=True),
        sa.Column("solution_code", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("solution_lang", sa.String(length=32), nullable=True),
        sa.Column("brute_force_code", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("brute_force_lang", sa.String(length=32), nullable=True),
        sa.Column("staging_rel_path", sa.String(length=255), nullable=True),
        sa.Column("diagnostic_log", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("finished_at", mysql.DATETIME(fsp=3), nullable=True),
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
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_testcase_gen_jobs")),
        sa.UniqueConstraint("job_uuid", name=op.f("uq_testcase_gen_jobs_job_uuid")),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_testcase_gen_jobs_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_testcase_gen_jobs_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["triggered_by"],
            ["users.id"],
            name=op.f("fk_testcase_gen_jobs_triggered_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["result_bundle_id"],
            ["test_bundles.id"],
            name=op.f("fk_testcase_gen_jobs_result_bundle_id_test_bundles"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "mode IN ('ai_auto','manual_generator','manual_inputs')",
            name=op.f("ck_testcase_gen_jobs_mode_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('queued','analyzing','generating_solution','verifying_samples',"
            "'generating_inputs','cross_checking','generating_outputs','materializing',"
            "'succeeded','halted_spj_required','failed','cancelled')",
            name=op.f("ck_testcase_gen_jobs_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_testcase_gen_jobs_status_created_at",
        "testcase_gen_jobs",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_testcase_gen_jobs_org_id_status",
        "testcase_gen_jobs",
        ["org_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_testcase_gen_jobs_problem_id_created_at",
        "testcase_gen_jobs",
        ["problem_id", sa.text("created_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_testcase_gen_jobs_problem_id_created_at", table_name="testcase_gen_jobs")
    op.drop_index("ix_testcase_gen_jobs_org_id_status", table_name="testcase_gen_jobs")
    op.drop_index("ix_testcase_gen_jobs_status_created_at", table_name="testcase_gen_jobs")
    op.drop_table("testcase_gen_jobs")
