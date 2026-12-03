from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.classroom import Classroom
from app.models.org_user import (
    DATETIME_UTC_MS,
    PK_BIGINT,
    UNSIGNED_BIGINT,
    Organization,
    User,
    UtcNow3,
    utc_now,
)

MYSQL_TABLE_OPTIONS: dict[str, str] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}


class UserDailyCheckin(Base):
    __tablename__ = "user_daily_checkins"
    __table_args__ = (
        UniqueConstraint("user_id", "checkin_date"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    checkin_date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    user: Mapped[User] = relationship("User")


class AttendanceSession(Base):
    __tablename__ = "attendance_sessions"
    __table_args__ = (
        CheckConstraint("status IN ('open','closed')", name="status_valid"),
        Index(
            "ix_attendance_sessions_org_id_class_id_opens_at",
            "org_id",
            "class_id",
            sa.desc("opens_at"),
        ),
        Index(None, "live_session_id"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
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
    created_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    live_session_id: Mapped[int | None] = mapped_column(UNSIGNED_BIGINT, nullable=True)
    title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    checkin_code: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="open",
        server_default=text("'open'"),
    )
    opens_at: Mapped[dt.datetime] = mapped_column(DATETIME_UTC_MS, nullable=False)
    closes_at: Mapped[dt.datetime] = mapped_column(DATETIME_UTC_MS, nullable=False)
    late_until: Mapped[dt.datetime] = mapped_column(DATETIME_UTC_MS, nullable=False)
    closed_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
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
    creator: Mapped[User] = relationship("User")
    records: Mapped[list[AttendanceRecord]] = relationship(
        "AttendanceRecord",
        back_populates="session",
        order_by="AttendanceRecord.student_id.asc()",
    )


class AttendanceRecord(Base):
    __tablename__ = "attendance_records"
    __table_args__ = (
        UniqueConstraint("session_id", "student_id"),
        CheckConstraint(
            "status IN ('present','late','excused','absent')",
            name="status_valid",
        ),
        Index(None, "org_id", "student_id", "status"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    session_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("attendance_sessions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    student_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="absent",
        server_default=text("'absent'"),
    )
    checked_in_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_by: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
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
    session: Mapped[AttendanceSession] = relationship(
        "AttendanceSession",
        back_populates="records",
    )
    student: Mapped[User] = relationship("User", foreign_keys=[student_id])
    updater: Mapped[User | None] = relationship("User", foreign_keys=[updated_by])


class AttendanceAuditLog(Base):
    __tablename__ = "attendance_audit_logs"
    __table_args__ = (
        CheckConstraint(
            "from_status IN ('present','late','excused','absent')",
            name="from_status_valid",
        ),
        CheckConstraint(
            "to_status IN ('present','late','excused','absent')",
            name="to_status_valid",
        ),
        Index(None, "session_id", "created_at"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    session_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("attendance_sessions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    record_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("attendance_records.id", ondelete="RESTRICT"),
        nullable=False,
    )
    student_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    from_status: Mapped[str] = mapped_column(String(32), nullable=False)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    organization: Mapped[Organization] = relationship("Organization")
    session: Mapped[AttendanceSession] = relationship("AttendanceSession")
    record: Mapped[AttendanceRecord] = relationship("AttendanceRecord")
    student: Mapped[User] = relationship("User", foreign_keys=[student_id])
    actor: Mapped[User] = relationship("User", foreign_keys=[actor_user_id])
