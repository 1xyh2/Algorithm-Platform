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
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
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
from app.models.problem import CHAR_36, MEDIUM_TEXT, MYSQL_TABLE_OPTIONS, Problem


class Submission(Base):
    __tablename__ = "submissions"
    __table_args__ = (
        UniqueConstraint("judge_job_id"),
        CheckConstraint(
            "context_type IN ('practice','contest','upsolving')",
            name="context_type_valid",
        ),
        CheckConstraint(
            "language IN ('cpp17','cpp20','python3','java21','go')",
            name="language_valid",
        ),
        CheckConstraint(
            "status IN ('pending','compiling','judging','finished')",
            name="status_valid",
        ),
        CheckConstraint(
            "verdict IS NULL OR verdict IN ('AC','WA','TLE','MLE','RE','CE','OLE','SE','PA')",
            name="verdict_valid",
        ),
        Index("ix_submissions_org_id_created_at", "org_id", sa.desc("created_at")),
        Index(
            "ix_submissions_context_problem_user_created",
            "context_type",
            "context_id",
            "problem_id",
            "user_id",
            "created_at",
        ),
        Index(
            "ix_submissions_user_id_problem_id_verdict_created_at",
            "user_id",
            "problem_id",
            "verdict",
            "created_at",
        ),
        Index(
            "ix_submissions_org_id_user_id_created_at",
            "org_id",
            "user_id",
            "created_at",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        nullable=False,
    )
    judge_job_id: Mapped[str] = mapped_column(CHAR_36, nullable=False)
    context_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="practice",
        server_default=text("'practice'"),
    )
    context_id: Mapped[int | None] = mapped_column(UNSIGNED_BIGINT, nullable=True)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    bundle_id: Mapped[str] = mapped_column(String(64), nullable=False)
    bundle_version: Mapped[int] = mapped_column(UNSIGNED_INT, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    verdict: Mapped[str | None] = mapped_column(String(16), nullable=True)
    time_ms: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    memory_kb: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    raw_score: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    max_score: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    passed_cases: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    total_cases: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    is_terminal: Mapped[bool] = mapped_column(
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
    finished_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)

    organization: Mapped[Organization | None] = relationship("Organization")
    user: Mapped[User] = relationship("User")
    problem: Mapped[Problem] = relationship("Problem")
    detail: Mapped[SubmissionDetail | None] = relationship(
        "SubmissionDetail",
        back_populates="submission",
        uselist=False,
    )


class SubmissionDetail(Base):
    __tablename__ = "submission_details"
    __table_args__ = (MYSQL_TABLE_OPTIONS,)

    submission_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("submissions.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    source_code: Mapped[str] = mapped_column(MEDIUM_TEXT, nullable=False)
    compile_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    case_results_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    submission: Mapped[Submission] = relationship("Submission", back_populates="detail")


class UserProblemStatus(Base):
    __tablename__ = "user_problem_status"
    __table_args__ = (
        CheckConstraint(
            "status IN ('attempted','ac')",
            name="status_valid",
        ),
        Index(
            "ix_user_problem_status_org_id_user_id_status",
            "org_id",
            "user_id",
            "status",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    first_ac_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    attempt_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=UtcNow3(),
    )

    organization: Mapped[Organization | None] = relationship("Organization")
    user: Mapped[User] = relationship("User")
    problem: Mapped[Problem] = relationship("Problem")
