"""Add S7 unified contest engine tables (contests, contest_target_classes, contest_problems, contest_participants).

Revision ID: 20261205_0014
Revises: 20261205_0013
Create Date: 2026-12-05 03:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261205_0014"
down_revision: str | Sequence[str] | None = "20261205_0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "contests",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("scoring_mode", sa.String(length=16), nullable=False),
        sa.Column("enrollment_mode", sa.String(length=16), nullable=False),
        sa.Column("access_code", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'draft'"),
        ),
        sa.Column("start_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column("end_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column(
            "freeze_minutes_before_end",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("unfrozen_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column(
            "upsolving_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "is_exam_mode",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "hide_standings_from_students",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "disclose_exam_rank_to_students",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "lock_workspace_tree",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "single_device_lock",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "announcements_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("(JSON_ARRAY())"),
        ),
        sa.Column(
            "standings_version",
            mysql.BIGINT(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("finalized_at", mysql.DATETIME(fsp=3), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contests")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_contests_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_contests_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "scoring_mode IN ('cf','icpc','oi','ioi')",
            name=op.f("ck_contests_scoring_mode_valid"),
        ),
        sa.CheckConstraint(
            "enrollment_mode IN ('classes','org_open','whitelist')",
            name=op.f("ck_contests_enrollment_mode_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('draft','scheduled','running','ended','finalized')",
            name=op.f("ck_contests_status_valid"),
        ),
        sa.CheckConstraint(
            "end_at > start_at",
            name=op.f("ck_contests_time_window_valid"),
        ),
        sa.CheckConstraint(
            "NOT is_exam_mode OR enrollment_mode IN ('classes','whitelist')",
            name=op.f("ck_contests_exam_mode_enrollment_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_contests_org_id_start_at",
        "contests",
        ["org_id", sa.text("start_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_contests_org_id_status_end_at",
        "contests",
        ["org_id", "status", "end_at"],
        unique=False,
    )
    op.create_index(
        "ix_contests_status_start_at_end_at",
        "contests",
        ["status", "start_at", "end_at"],
        unique=False,
    )

    op.create_table(
        "contest_target_classes",
        sa.Column("contest_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("class_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint(
            "contest_id",
            "class_id",
            name=op.f("pk_contest_target_classes"),
        ),
        sa.ForeignKeyConstraint(
            ["contest_id"],
            ["contests.id"],
            name=op.f("fk_contest_target_classes_contest_id_contests"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["class_id"],
            ["classes.id"],
            name=op.f("fk_contest_target_classes_class_id_classes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_contest_target_classes_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_contest_target_classes_class_id_contest_id",
        "contest_target_classes",
        ["class_id", "contest_id"],
        unique=False,
    )

    op.create_table(
        "contest_problems",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("contest_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("label", sa.String(length=8), nullable=False),
        sa.Column(
            "sort_order",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "max_score",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("100"),
        ),
        sa.Column(
            "wrong_penalty",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("pinned_bundle_id", sa.String(length=64), nullable=True),
        sa.Column("pinned_bundle_version", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("pinned_time_limit_ms", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("pinned_memory_limit_kb", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("pinned_at", mysql.DATETIME(fsp=3), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contest_problems")),
        sa.UniqueConstraint(
            "contest_id",
            "problem_id",
            name=op.f("uq_contest_problems_contest_id_problem_id"),
        ),
        sa.UniqueConstraint(
            "contest_id",
            "label",
            name=op.f("uq_contest_problems_contest_id_label"),
        ),
        sa.ForeignKeyConstraint(
            ["contest_id"],
            ["contests.id"],
            name=op.f("fk_contest_problems_contest_id_contests"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_contest_problems_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_contest_problems_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_contest_problems_contest_id_sort_order",
        "contest_problems",
        ["contest_id", "sort_order"],
        unique=False,
    )
    op.create_index(
        "ix_contest_problems_problem_id_contest_id",
        "contest_problems",
        ["problem_id", "contest_id"],
        unique=False,
    )
    op.create_index(
        "ix_contest_problems_pinned_bundle_id_pinned_bundle_version",
        "contest_problems",
        ["pinned_bundle_id", "pinned_bundle_version"],
        unique=False,
    )

    op.create_table(
        "contest_participants",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("contest_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("enrolled_via", sa.String(length=16), nullable=False),
        sa.Column(
            "participation_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'enrolled'"),
        ),
        sa.Column(
            "submission_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "score",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "solved_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "penalty",
            mysql.BIGINT(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("last_effective_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column(
            "problem_states_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("(JSON_OBJECT())"),
        ),
        sa.Column(
            "proctor_alerts_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("(JSON_ARRAY())"),
        ),
        sa.Column("active_exam_session_id", sa.String(length=128), nullable=True),
        sa.Column("active_exam_ip", sa.String(length=64), nullable=True),
        sa.Column("final_rank", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("total_participants", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("final_score", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column(
            "is_finalized",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("finalized_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column(
            "joined_at",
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contest_participants")),
        sa.UniqueConstraint(
            "contest_id",
            "user_id",
            name=op.f("uq_contest_participants_contest_id_user_id"),
        ),
        sa.ForeignKeyConstraint(
            ["contest_id"],
            ["contests.id"],
            name=op.f("fk_contest_participants_contest_id_contests"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_contest_participants_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_contest_participants_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "enrolled_via IN ('class','self','whitelist')",
            name=op.f("ck_contest_participants_enrolled_via_valid"),
        ),
        sa.CheckConstraint(
            "participation_status IN ('enrolled','active','absent')",
            name=op.f("ck_contest_participants_participation_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_contest_participants_contest_id_score_penalty",
        "contest_participants",
        ["contest_id", sa.text("score DESC"), "penalty"],
        unique=False,
    )
    op.create_index(
        "ix_contest_participants_user_id_finalized_at",
        "contest_participants",
        ["user_id", sa.text("finalized_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_contest_participants_org_id_user_id",
        "contest_participants",
        ["org_id", "user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_contest_participants_org_id_user_id", table_name="contest_participants")
    op.drop_index("ix_contest_participants_user_id_finalized_at", table_name="contest_participants")
    op.drop_index(
        "ix_contest_participants_contest_id_score_penalty",
        table_name="contest_participants",
    )
    op.drop_table("contest_participants")

    op.drop_index(
        "ix_contest_problems_pinned_bundle_id_pinned_bundle_version",
        table_name="contest_problems",
    )
    op.drop_index("ix_contest_problems_problem_id_contest_id", table_name="contest_problems")
    op.drop_index("ix_contest_problems_contest_id_sort_order", table_name="contest_problems")
    op.drop_table("contest_problems")

    op.drop_index(
        "ix_contest_target_classes_class_id_contest_id",
        table_name="contest_target_classes",
    )
    op.drop_table("contest_target_classes")

    op.drop_index("ix_contests_status_start_at_end_at", table_name="contests")
    op.drop_index("ix_contests_org_id_status_end_at", table_name="contests")
    op.drop_index("ix_contests_org_id_start_at", table_name="contests")
    op.drop_table("contests")
