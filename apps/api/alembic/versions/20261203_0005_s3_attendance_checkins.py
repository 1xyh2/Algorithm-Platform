"""Add S3 dual-track attendance and daily check-in tables.

Revision ID: 20261203_0005
Revises: 20261203_0004
Create Date: 2026-12-03 15:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261203_0005"
down_revision: str | Sequence[str] | None = "20261203_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_daily_checkins",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("checkin_date", sa.Date(), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_daily_checkins")),
        sa.UniqueConstraint(
            "user_id",
            "checkin_date",
            name=op.f("uq_user_daily_checkins_user_id_checkin_date"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_daily_checkins_user_id_users"),
            ondelete="CASCADE",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )

    op.create_table(
        "attendance_sessions",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("class_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("created_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("live_session_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("title", sa.String(length=128), nullable=True),
        sa.Column("checkin_code", sa.String(length=12), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'open'"),
        ),
        sa.Column("opens_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column("closes_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column("late_until", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column("closed_at", mysql.DATETIME(fsp=3), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attendance_sessions")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_attendance_sessions_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["class_id"],
            ["classes.id"],
            name=op.f("fk_attendance_sessions_class_id_classes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_attendance_sessions_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('open','closed')",
            name=op.f("ck_attendance_sessions_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_attendance_sessions_org_id_class_id_opens_at",
        "attendance_sessions",
        ["org_id", "class_id", sa.text("opens_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_attendance_sessions_live_session_id",
        "attendance_sessions",
        ["live_session_id"],
        unique=False,
    )

    op.create_table(
        "attendance_records",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("session_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("student_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'absent'"),
        ),
        sa.Column("checked_in_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.Column("updated_by", mysql.BIGINT(unsigned=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attendance_records")),
        sa.UniqueConstraint(
            "session_id",
            "student_id",
            name=op.f("uq_attendance_records_session_id_student_id"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_attendance_records_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["attendance_sessions.id"],
            name=op.f("fk_attendance_records_session_id_attendance_sessions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_attendance_records_student_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_attendance_records_updated_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('present','late','excused','absent')",
            name=op.f("ck_attendance_records_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_attendance_records_org_id_student_id_status",
        "attendance_records",
        ["org_id", "student_id", "status"],
        unique=False,
    )

    op.create_table(
        "attendance_audit_logs",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("session_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("record_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("student_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("actor_user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("from_status", sa.String(length=32), nullable=False),
        sa.Column("to_status", sa.String(length=32), nullable=False),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attendance_audit_logs")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_attendance_audit_logs_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["attendance_sessions.id"],
            name=op.f("fk_attendance_audit_logs_session_id_attendance_sessions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["record_id"],
            ["attendance_records.id"],
            name=op.f("fk_attendance_audit_logs_record_id_attendance_records"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_attendance_audit_logs_student_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_attendance_audit_logs_actor_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "from_status IN ('present','late','excused','absent')",
            name=op.f("ck_attendance_audit_logs_from_status_valid"),
        ),
        sa.CheckConstraint(
            "to_status IN ('present','late','excused','absent')",
            name=op.f("ck_attendance_audit_logs_to_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_attendance_audit_logs_session_id_created_at",
        "attendance_audit_logs",
        ["session_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_attendance_audit_logs_session_id_created_at",
        table_name="attendance_audit_logs",
    )
    op.drop_table("attendance_audit_logs")

    op.drop_index(
        "ix_attendance_records_org_id_student_id_status",
        table_name="attendance_records",
    )
    op.drop_table("attendance_records")

    op.drop_index(
        "ix_attendance_sessions_live_session_id",
        table_name="attendance_sessions",
    )
    op.drop_index(
        "ix_attendance_sessions_org_id_class_id_opens_at",
        table_name="attendance_sessions",
    )
    op.drop_table("attendance_sessions")

    op.drop_table("user_daily_checkins")
