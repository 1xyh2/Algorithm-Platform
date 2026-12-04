from __future__ import annotations

import datetime as dt
from typing import Any

import sqlalchemy as sa
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql.functions import FunctionElement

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
from app.models.problem import MYSQL_TABLE_OPTIONS, EmptyJsonArray, Problem

CONTEST_SCORING_MODES: tuple[str, ...] = ("cf", "icpc", "oi", "ioi")
CONTEST_ENROLLMENT_MODES: tuple[str, ...] = ("classes", "org_open", "whitelist")
CONTEST_STATUSES: tuple[str, ...] = ("draft", "scheduled", "running", "ended", "finalized")
CONTEST_ENROLLED_VIA_VALUES: tuple[str, ...] = ("class", "self", "whitelist")
CONTEST_PARTICIPATION_STATUSES: tuple[str, ...] = ("enrolled", "active", "absent")


class EmptyJsonObject(FunctionElement):
    type = JSON()
    inherit_cache = True


@compiles(EmptyJsonObject, "mysql")
def _compile_empty_json_object_mysql(
    _element: EmptyJsonObject, _compiler: object, **_kw: object
) -> str:
    return "(JSON_OBJECT())"


@compiles(EmptyJsonObject)
def _compile_empty_json_object_default(
    _element: EmptyJsonObject, _compiler: object, **_kw: object
) -> str:
    return "'{}'"


class Contest(Base):
    __tablename__ = "contests"
    __table_args__ = (
        CheckConstraint(
            "scoring_mode IN ('cf','icpc','oi','ioi')",
            name="scoring_mode_valid",
        ),
        CheckConstraint(
            "enrollment_mode IN ('classes','org_open','whitelist')",
            name="enrollment_mode_valid",
        ),
        CheckConstraint(
            "status IN ('draft','scheduled','running','ended','finalized')",
            name="status_valid",
        ),
        CheckConstraint(
            "end_at > start_at",
            name="time_window_valid",
        ),
        CheckConstraint(
            "NOT is_exam_mode OR enrollment_mode IN ('classes','whitelist')",
            name="exam_mode_enrollment_valid",
        ),
        Index("ix_contests_org_id_start_at", "org_id", sa.desc("start_at")),
        Index("ix_contests_org_id_status_end_at", "org_id", "status", "end_at"),
        Index("ix_contests_status_start_at_end_at", "status", "start_at", "end_at"),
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
    scoring_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    enrollment_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    access_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="draft",
        server_default=text("'draft'"),
    )
    start_at: Mapped[dt.datetime] = mapped_column(DATETIME_UTC_MS, nullable=False)
    end_at: Mapped[dt.datetime] = mapped_column(DATETIME_UTC_MS, nullable=False)
    freeze_minutes_before_end: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    unfrozen_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    upsolving_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    is_exam_mode: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    hide_standings_from_students: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    disclose_exam_rank_to_students: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    lock_workspace_tree: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    single_device_lock: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    announcements_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=EmptyJsonArray(),
    )
    standings_version: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    finalized_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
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
    target_classes: Mapped[list[ContestTargetClass]] = relationship(
        "ContestTargetClass",
        back_populates="contest",
        cascade="all, delete-orphan",
        order_by="ContestTargetClass.class_id.asc()",
    )
    problem_links: Mapped[list[ContestProblem]] = relationship(
        "ContestProblem",
        back_populates="contest",
        cascade="all, delete-orphan",
        order_by="ContestProblem.sort_order.asc()",
    )
    participants: Mapped[list[ContestParticipant]] = relationship(
        "ContestParticipant",
        back_populates="contest",
        cascade="all, delete-orphan",
        order_by="ContestParticipant.id.asc()",
    )


class ContestTargetClass(Base):
    __tablename__ = "contest_target_classes"
    __table_args__ = (
        Index("ix_contest_target_classes_class_id_contest_id", "class_id", "contest_id"),
        MYSQL_TABLE_OPTIONS,
    )

    contest_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("contests.id", ondelete="CASCADE"),
        primary_key=True,
    )
    class_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("classes.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    contest: Mapped[Contest] = relationship("Contest", back_populates="target_classes")
    classroom: Mapped[Classroom] = relationship("Classroom", foreign_keys=[class_id])
    organization: Mapped[Organization] = relationship("Organization")


class ContestProblem(Base):
    __tablename__ = "contest_problems"
    __table_args__ = (
        UniqueConstraint("contest_id", "problem_id"),
        UniqueConstraint("contest_id", "label"),
        Index("ix_contest_problems_contest_id_sort_order", "contest_id", "sort_order"),
        Index("ix_contest_problems_problem_id_contest_id", "problem_id", "contest_id"),
        Index(
            "ix_contest_problems_pinned_bundle_id_pinned_bundle_version",
            "pinned_bundle_id",
            "pinned_bundle_version",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    contest_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("contests.id", ondelete="CASCADE"),
        nullable=False,
    )
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        nullable=False,
    )
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    label: Mapped[str] = mapped_column(String(8), nullable=False)
    sort_order: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    max_score: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=100,
        server_default=text("100"),
    )
    wrong_penalty: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    pinned_bundle_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pinned_bundle_version: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    pinned_time_limit_ms: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    pinned_memory_limit_kb: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    pinned_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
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

    contest: Mapped[Contest] = relationship("Contest", back_populates="problem_links")
    problem: Mapped[Problem] = relationship("Problem")
    organization: Mapped[Organization] = relationship("Organization")


class ContestParticipant(Base):
    __tablename__ = "contest_participants"
    __table_args__ = (
        UniqueConstraint("contest_id", "user_id"),
        CheckConstraint(
            "enrolled_via IN ('class','self','whitelist')",
            name="enrolled_via_valid",
        ),
        CheckConstraint(
            "participation_status IN ('enrolled','active','absent')",
            name="participation_status_valid",
        ),
        Index(
            "ix_contest_participants_contest_id_score_penalty",
            "contest_id",
            sa.desc("score"),
            "penalty",
        ),
        Index(
            "ix_contest_participants_user_id_finalized_at",
            "user_id",
            sa.desc("finalized_at"),
        ),
        Index("ix_contest_participants_org_id_user_id", "org_id", "user_id"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    contest_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("contests.id", ondelete="CASCADE"),
        nullable=False,
    )
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    enrolled_via: Mapped[str] = mapped_column(String(16), nullable=False)
    participation_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="enrolled",
        server_default=text("'enrolled'"),
    )
    submission_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    score: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    solved_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    penalty: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    last_effective_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    problem_states_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        server_default=EmptyJsonObject(),
    )
    proctor_alerts_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=EmptyJsonArray(),
    )
    active_exam_session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    active_exam_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    final_rank: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    total_participants: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    final_score: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    is_finalized: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    finalized_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    joined_at: Mapped[dt.datetime] = mapped_column(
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

    contest: Mapped[Contest] = relationship("Contest", back_populates="participants")
    organization: Mapped[Organization] = relationship("Organization")
    user: Mapped[User] = relationship("User", foreign_keys=[user_id])
