"""Add S8 live classroom tables (live_sessions, live_whiteboard_snapshots) and Phase 3 seam amendments.

Revision ID: 20261206_0015
Revises: 20261205_0014
Create Date: 2026-12-06 00:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261206_0015"
down_revision: str | Sequence[str] | None = "20261205_0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "live_sessions",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("public_id", mysql.CHAR(length=36), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("class_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("started_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("ended_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("title", sa.String(length=160), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
        sa.Column("end_reason", sa.String(length=32), nullable=True),
        sa.Column("resumed_from_snapshot_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "active_flag",
            mysql.TINYINT(unsigned=True),
            sa.Computed("IF(status = 'active', 1, NULL)", persisted=True),
            nullable=True,
        ),
        sa.Column(
            "started_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column(
            "last_teacher_seen_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column("ended_at", mysql.DATETIME(fsp=3), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_live_sessions")),
        sa.UniqueConstraint("public_id", name=op.f("uq_live_sessions_public_id")),
        sa.UniqueConstraint(
            "class_id",
            "active_flag",
            name="uq_live_sessions_class_active",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_live_sessions_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["class_id"],
            ["classes.id"],
            name=op.f("fk_live_sessions_class_id_classes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["started_by"],
            ["users.id"],
            name=op.f("fk_live_sessions_started_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["ended_by"],
            ["users.id"],
            name=op.f("fk_live_sessions_ended_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('active','ended')",
            name=op.f("ck_live_sessions_status_valid"),
        ),
        sa.CheckConstraint(
            "end_reason IS NULL OR end_reason IN ('manual','timeout_4h','teacher_idle_30m','org_suspended','org_archived')",
            name=op.f("ck_live_sessions_end_reason_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_live_sessions_org_status_started",
        "live_sessions",
        ["org_id", "status", sa.text("started_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_live_sessions_status_started",
        "live_sessions",
        ["status", "started_at"],
        unique=False,
    )

    op.create_table(
        "live_whiteboard_snapshots",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("live_session_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("class_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("created_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("snapshot_type", sa.String(length=32), nullable=False),
        sa.Column("label", sa.String(length=160), nullable=True),
        sa.Column(
            "page_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("active_page_id", sa.String(length=64), nullable=False),
        sa.Column("scene_json", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("preview_asset_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("expires_at", mysql.DATETIME(fsp=3), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_live_whiteboard_snapshots")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_live_whiteboard_snapshots_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["live_session_id"],
            ["live_sessions.id"],
            name=op.f("fk_live_whiteboard_snapshots_live_session_id_live_sessions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["class_id"],
            ["classes.id"],
            name=op.f("fk_live_whiteboard_snapshots_class_id_classes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_live_whiteboard_snapshots_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["preview_asset_id"],
            ["media_assets.id"],
            name=op.f("fk_live_whiteboard_snapshots_preview_asset_id_media_assets"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "snapshot_type IN ('manual','auto_end')",
            name=op.f("ck_live_whiteboard_snapshots_type_valid"),
        ),
        sa.CheckConstraint(
            "page_count >= 1 AND page_count <= 10",
            name=op.f("ck_live_whiteboard_snapshots_page_count"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_live_wb_snapshots_org_class_created",
        "live_whiteboard_snapshots",
        ["org_id", "class_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_live_wb_snapshots_expires_at",
        "live_whiteboard_snapshots",
        ["expires_at"],
        unique=False,
    )

    op.create_foreign_key(
        op.f("fk_attendance_sessions_live_session_id_live_sessions"),
        "attendance_sessions",
        "live_sessions",
        ["live_session_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.add_column(
        "media_assets",
        sa.Column("attached_target_type", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "media_assets",
        sa.Column("attached_target_id", mysql.BIGINT(unsigned=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_media_assets_attached_target_type_valid"),
        "media_assets",
        "attached_target_type IS NULL OR attached_target_type IN ('problem','live_session','live_whiteboard_snapshot','code_template','discussion_thread','discussion_reply','template_comment')",
    )
    op.create_index(
        "ix_media_assets_attached_target",
        "media_assets",
        ["attached_target_type", "attached_target_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_media_assets_attached_target", table_name="media_assets")
    op.drop_constraint(
        op.f("ck_media_assets_attached_target_type_valid"),
        "media_assets",
        type_="check",
    )
    op.drop_column("media_assets", "attached_target_id")
    op.drop_column("media_assets", "attached_target_type")

    op.drop_constraint(
        op.f("fk_attendance_sessions_live_session_id_live_sessions"),
        "attendance_sessions",
        type_="foreignkey",
    )

    op.drop_index("ix_live_wb_snapshots_expires_at", table_name="live_whiteboard_snapshots")
    op.drop_index("ix_live_wb_snapshots_org_class_created", table_name="live_whiteboard_snapshots")
    op.drop_table("live_whiteboard_snapshots")

    op.drop_index("ix_live_sessions_status_started", table_name="live_sessions")
    op.drop_index("ix_live_sessions_org_status_started", table_name="live_sessions")
    op.drop_table("live_sessions")
