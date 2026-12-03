from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.org_user import (
    DATETIME_UTC_MS,
    PK_BIGINT,
    UNSIGNED_BIGINT,
    Organization,
    User,
    UtcNow3,
    utc_now,
)


class Classroom(Base):
    __tablename__ = "classes"
    __table_args__ = (
        CheckConstraint("status IN ('active','archived')", name="status_valid"),
        Index(None, "org_id", "status"),
        {
            "mysql_engine": "InnoDB",
            "mysql_charset": "utf8mb4",
            "mysql_collate": "utf8mb4_0900_ai_ci",
        },
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="active",
        server_default=text("'active'"),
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
    teacher_links: Mapped[list[ClassTeacher]] = relationship(
        "ClassTeacher",
        back_populates="classroom",
        cascade="all, delete-orphan",
    )
    student_links: Mapped[list[ClassStudent]] = relationship(
        "ClassStudent",
        back_populates="classroom",
        cascade="all, delete-orphan",
    )


class ClassTeacher(Base):
    __tablename__ = "class_teachers"
    __table_args__ = (
        Index(None, "org_id", "teacher_id"),
        {
            "mysql_engine": "InnoDB",
            "mysql_charset": "utf8mb4",
            "mysql_collate": "utf8mb4_0900_ai_ci",
        },
    )

    class_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("classes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    teacher_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    is_lead: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    assigned_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    classroom: Mapped[Classroom] = relationship("Classroom", back_populates="teacher_links")
    teacher: Mapped[User] = relationship("User")


class ClassStudent(Base):
    __tablename__ = "class_students"
    __table_args__ = (
        Index(None, "org_id", "student_id"),
        {
            "mysql_engine": "InnoDB",
            "mysql_charset": "utf8mb4",
            "mysql_collate": "utf8mb4_0900_ai_ci",
        },
    )

    class_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("classes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    student_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    enrolled_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    classroom: Mapped[Classroom] = relationship("Classroom", back_populates="student_links")
    student: Mapped[User] = relationship("User")
