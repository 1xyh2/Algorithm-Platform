"""Add S7 assignment engine tables (assignments, assignment_problems, assignment_targets).

Revision ID: 20261205_0013
Revises: 20261204_0012
Create Date: 2026-12-05 00:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261205_0013"
down_revision: str | Sequence[str] | None = "20261204_0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "assignments",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'draft'"),
        ),
        sa.Column("published_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("due_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column(
            "hard_deadline",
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
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assignments")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_assignments_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_assignments_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('draft','published','archived')",
            name=op.f("ck_assignments_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_assignments_org_id_status_due_at",
        "assignments",
        ["org_id", "status", "due_at"],
        unique=False,
    )
    op.create_index(
        "ix_assignments_org_id_created_at",
        "assignments",
        ["org_id", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "assignment_problems",
        sa.Column("assignment_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "sort_order",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("assignment_id", "problem_id", name=op.f("pk_assignment_problems")),
        sa.ForeignKeyConstraint(
            ["assignment_id"],
            ["assignments.id"],
            name=op.f("fk_assignment_problems_assignment_id_assignments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_assignment_problems_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_assignment_problems_assignment_id_sort_order",
        "assignment_problems",
        ["assignment_id", "sort_order"],
        unique=False,
    )
    op.create_index(
        "ix_assignment_problems_problem_id_assignment_id",
        "assignment_problems",
        ["problem_id", "assignment_id"],
        unique=False,
    )

    op.create_table(
        "assignment_targets",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("assignment_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("target_type", sa.String(length=16), nullable=False),
        sa.Column("class_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("student_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "target_ref_id",
            mysql.BIGINT(unsigned=True),
            sa.Computed("COALESCE(class_id, student_id)", persisted=True),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assignment_targets")),
        sa.UniqueConstraint(
            "assignment_id",
            "target_type",
            "target_ref_id",
            name=op.f("uq_assignment_targets_assignment_id_target_type_target_ref_id"),
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id"],
            ["assignments.id"],
            name=op.f("fk_assignment_targets_assignment_id_assignments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_assignment_targets_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["class_id"],
            ["classes.id"],
            name=op.f("fk_assignment_targets_class_id_classes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_assignment_targets_student_id_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "target_type IN ('class','student')",
            name=op.f("ck_assignment_targets_target_type_valid"),
        ),
        sa.CheckConstraint(
            "(target_type = 'class' AND class_id IS NOT NULL AND student_id IS NULL) OR "
            "(target_type = 'student' AND student_id IS NOT NULL AND class_id IS NULL)",
            name=op.f("ck_assignment_targets_target_exclusivity"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_assignment_targets_class_id_assignment_id",
        "assignment_targets",
        ["class_id", "assignment_id"],
        unique=False,
    )
    op.create_index(
        "ix_assignment_targets_student_id_assignment_id",
        "assignment_targets",
        ["student_id", "assignment_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_assignment_targets_student_id_assignment_id", table_name="assignment_targets")
    op.drop_index("ix_assignment_targets_class_id_assignment_id", table_name="assignment_targets")
    op.drop_table("assignment_targets")

    op.drop_index(
        "ix_assignment_problems_problem_id_assignment_id",
        table_name="assignment_problems",
    )
    op.drop_index(
        "ix_assignment_problems_assignment_id_sort_order",
        table_name="assignment_problems",
    )
    op.drop_table("assignment_problems")

    op.drop_index("ix_assignments_org_id_created_at", table_name="assignments")
    op.drop_index("ix_assignments_org_id_status_due_at", table_name="assignments")
    op.drop_table("assignments")
