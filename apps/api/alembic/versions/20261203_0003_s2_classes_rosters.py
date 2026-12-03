"""Add S2 classes, class_teachers, and class_students tables.

Revision ID: 20261203_0003
Revises: 20261203_0002
Create Date: 2026-12-03 11:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261203_0003"
down_revision: str | Sequence[str] | None = "20261203_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "classes",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'active'"),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_classes")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_classes_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('active','archived')",
            name=op.f("ck_classes_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_classes_org_id_status",
        "classes",
        ["org_id", "status"],
        unique=False,
    )

    op.create_table(
        "class_teachers",
        sa.Column("class_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("teacher_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "is_lead",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "assigned_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("class_id", "teacher_id", name=op.f("pk_class_teachers")),
        sa.ForeignKeyConstraint(
            ["class_id"],
            ["classes.id"],
            name=op.f("fk_class_teachers_class_id_classes"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["teacher_id"],
            ["users.id"],
            name=op.f("fk_class_teachers_teacher_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_class_teachers_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_class_teachers_org_id_teacher_id",
        "class_teachers",
        ["org_id", "teacher_id"],
        unique=False,
    )

    op.create_table(
        "class_students",
        sa.Column("class_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("student_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "enrolled_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("class_id", "student_id", name=op.f("pk_class_students")),
        sa.ForeignKeyConstraint(
            ["class_id"],
            ["classes.id"],
            name=op.f("fk_class_students_class_id_classes"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_class_students_student_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_class_students_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_class_students_org_id_student_id",
        "class_students",
        ["org_id", "student_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_class_students_org_id_student_id", table_name="class_students")
    op.drop_table("class_students")
    op.drop_index("ix_class_teachers_org_id_teacher_id", table_name="class_teachers")
    op.drop_table("class_teachers")
    op.drop_index("ix_classes_org_id_status", table_name="classes")
    op.drop_table("classes")
