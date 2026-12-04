from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    String,
    Text,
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
    UNSIGNED_INT,
    Organization,
    User,
    UtcNow3,
    utc_now,
)
from app.models.problem import MYSQL_TABLE_OPTIONS, Problem

ASSIGNMENT_STATUSES: tuple[str, ...] = ("draft", "published", "archived")
ASSIGNMENT_TARGET_TYPES: tuple[str, ...] = ("class", "student")


class Assignment(Base):
    __tablename__ = "assignments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft','published','archived')",
            name="status_valid",
        ),
        Index("ix_assignments_org_id_status_due_at", "org_id", "status", "due_at"),
        Index("ix_assignments_org_id_created_at", "org_id", sa.desc("created_at")),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="draft",
        server_default=text("'draft'"),
    )
    published_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    due_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    hard_deadline: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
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
    creator: Mapped[User] = relationship("User", foreign_keys=[created_by])
    problem_links: Mapped[list[AssignmentProblem]] = relationship(
        "AssignmentProblem",
        back_populates="assignment",
        cascade="all, delete-orphan",
        order_by="AssignmentProblem.sort_order.asc()",
    )
    targets: Mapped[list[AssignmentTarget]] = relationship(
        "AssignmentTarget",
        back_populates="assignment",
        cascade="all, delete-orphan",
        order_by="AssignmentTarget.id.asc()",
    )


class AssignmentProblem(Base):
    __tablename__ = "assignment_problems"
    __table_args__ = (
        Index("ix_assignment_problems_assignment_id_sort_order", "assignment_id", "sort_order"),
        Index("ix_assignment_problems_problem_id_assignment_id", "problem_id", "assignment_id"),
        MYSQL_TABLE_OPTIONS,
    )

    assignment_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("assignments.id", ondelete="CASCADE"),
        primary_key=True,
    )
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    sort_order: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    assignment: Mapped[Assignment] = relationship("Assignment", back_populates="problem_links")
    problem: Mapped[Problem] = relationship("Problem")


class AssignmentTarget(Base):
    __tablename__ = "assignment_targets"
    __table_args__ = (
        UniqueConstraint("assignment_id", "target_type", "target_ref_id"),
        CheckConstraint(
            "target_type IN ('class','student')",
            name="target_type_valid",
        ),
        CheckConstraint(
            "(target_type = 'class' AND class_id IS NOT NULL AND student_id IS NULL) OR "
            "(target_type = 'student' AND student_id IS NOT NULL AND class_id IS NULL)",
            name="target_exclusivity",
        ),
        Index("ix_assignment_targets_class_id_assignment_id", "class_id", "assignment_id"),
        Index("ix_assignment_targets_student_id_assignment_id", "student_id", "assignment_id"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    assignment_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("assignments.id", ondelete="CASCADE"),
        nullable=False,
    )
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    class_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("classes.id", ondelete="RESTRICT"),
        nullable=True,
    )
    student_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    target_ref_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        Computed("COALESCE(class_id, student_id)", persisted=True),
        nullable=False,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    assignment: Mapped[Assignment] = relationship("Assignment", back_populates="targets")
    organization: Mapped[Organization] = relationship("Organization")
    classroom: Mapped[Classroom | None] = relationship("Classroom", foreign_keys=[class_id])
    student: Mapped[User | None] = relationship("User", foreign_keys=[student_id])
