from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from sqlalchemy import (
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.classroom import Classroom
from app.models.org_user import (
    DATETIME_UTC_MS,
    PK_BIGINT,
    UNSIGNED_BIGINT,
    UNSIGNED_INT,
    Organization,
    User,
    UtcNow3,
    utc_now,
)
from app.models.problem import CHAR_36, MYSQL_TABLE_OPTIONS, MediaAsset
from app.models.workspace import UNSIGNED_TINYINT

LONG_TEXT = Text().with_variant(mysql.LONGTEXT(), "mysql")

LIVE_SESSION_STATUSES: tuple[str, ...] = ("active", "ended")
LIVE_SESSION_END_REASONS: tuple[str, ...] = (
    "manual",
    "timeout_4h",
    "teacher_idle_30m",
    "org_suspended",
    "org_archived",
)
WHITEBOARD_SNAPSHOT_TYPES: tuple[str, ...] = ("manual", "auto_end")


class LiveSession(Base):
    __tablename__ = "live_sessions"
    __table_args__ = (
        UniqueConstraint("public_id"),
        UniqueConstraint("class_id", "active_flag", name="uq_live_sessions_class_active"),
        CheckConstraint("status IN ('active','ended')", name="status_valid"),
        CheckConstraint(
            "end_reason IS NULL OR end_reason IN ('manual','timeout_4h','teacher_idle_30m','org_suspended','org_archived')",
            name="end_reason_valid",
        ),
        Index(
            "ix_live_sessions_org_status_started",
            "org_id",
            "status",
            sa.desc("started_at"),
        ),
        Index("ix_live_sessions_status_started", "status", "started_at"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(CHAR_36, nullable=False)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    class_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("classes.id", ondelete="RESTRICT"),
        nullable=False,
    )
    started_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    ended_by: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    title: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="active",
        server_default=text("'active'"),
    )
    end_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    resumed_from_snapshot_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        nullable=True,
    )
    active_flag: Mapped[int | None] = mapped_column(
        UNSIGNED_TINYINT,
        Computed("CASE WHEN status = 'active' THEN 1 ELSE NULL END", persisted=True),
        nullable=True,
    )
    started_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )
    last_teacher_seen_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )
    ended_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=UtcNow3(),
    )

    organization: Mapped[Organization] = relationship("Organization")
    classroom: Mapped[Classroom] = relationship("Classroom")
    starter: Mapped[User] = relationship("User", foreign_keys=[started_by])
    ender: Mapped[User | None] = relationship("User", foreign_keys=[ended_by])
    whiteboard_snapshots: Mapped[list[LiveWhiteboardSnapshot]] = relationship(
        "LiveWhiteboardSnapshot",
        back_populates="live_session",
        cascade="all, delete-orphan",
    )


class LiveWhiteboardSnapshot(Base):
    __tablename__ = "live_whiteboard_snapshots"
    __table_args__ = (
        CheckConstraint("snapshot_type IN ('manual','auto_end')", name="type_valid"),
        CheckConstraint("page_count >= 1 AND page_count <= 10", name="page_count"),
        Index(
            "ix_live_wb_snapshots_org_class_created",
            "org_id",
            "class_id",
            sa.desc("created_at"),
        ),
        Index("ix_live_wb_snapshots_expires_at", "expires_at"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    live_session_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("live_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    class_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("classes.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    snapshot_type: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str | None] = mapped_column(String(160), nullable=True)
    page_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    active_page_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scene_json: Mapped[str] = mapped_column(LONG_TEXT, nullable=False)
    preview_asset_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("media_assets.id", ondelete="SET NULL"),
        nullable=True,
    )
    expires_at: Mapped[dt.datetime] = mapped_column(DATETIME_UTC_MS, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    organization: Mapped[Organization] = relationship("Organization")
    live_session: Mapped[LiveSession] = relationship(
        "LiveSession",
        back_populates="whiteboard_snapshots",
    )
    classroom: Mapped[Classroom] = relationship("Classroom")
    creator: Mapped[User] = relationship("User")
    preview_asset: Mapped[MediaAsset | None] = relationship("MediaAsset")
