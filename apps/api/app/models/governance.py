from __future__ import annotations

import datetime as dt
from typing import Any

import sqlalchemy as sa
from sqlalchemy import (
    JSON,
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
from app.models.org_user import (
    DATETIME_UTC_MS,
    PK_BIGINT,
    UNSIGNED_BIGINT,
    Organization,
    User,
    UtcNow3,
    utc_now,
)
from app.models.problem import MYSQL_TABLE_OPTIONS, Problem, TestBundle
from app.models.submission import Submission
from app.models.workspace import UNSIGNED_TINYINT

PROMOTION_REQUEST_STATUSES: tuple[str, ...] = ("pending", "approved", "rejected", "withdrawn")
EDIT_PROPOSAL_STATUSES: tuple[str, ...] = ("pending", "applied", "rejected", "withdrawn")
EDIT_PROPOSAL_TYPES: tuple[str, ...] = (
    "statement",
    "limits",
    "tags",
    "testdata_note",
    "general",
)
DATA_ISSUE_REASON_CATEGORIES: tuple[str, ...] = (
    "wrong_output",
    "invalid_input",
    "time_limit",
    "spj_needed",
    "other",
)
DATA_ISSUE_REPORT_STATUSES: tuple[str, ...] = ("open", "downgraded", "resolved", "dismissed")


class PromotionRequest(Base):
    __tablename__ = "promotion_requests"
    __table_args__ = (
        UniqueConstraint("problem_id", "pending_flag"),
        CheckConstraint(
            "status IN ('pending','approved','rejected','withdrawn')",
            name="status_valid",
        ),
        Index("ix_promotion_requests_status_created_at", "status", "created_at"),
        Index(
            "ix_promotion_requests_origin_org_id_status_created_at",
            "origin_org_id",
            "status",
            sa.desc("created_at"),
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        nullable=False,
    )
    origin_org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    requested_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    request_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    pending_flag: Mapped[int | None] = mapped_column(
        UNSIGNED_TINYINT,
        Computed("CASE WHEN status = 'pending' THEN 1 ELSE NULL END", persisted=True),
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

    problem: Mapped[Problem] = relationship("Problem")
    origin_org: Mapped[Organization] = relationship("Organization")
    requester: Mapped[User] = relationship("User", foreign_keys=[requested_by])
    reviewer: Mapped[User | None] = relationship("User", foreign_keys=[reviewed_by])


class ProblemEditProposal(Base):
    __tablename__ = "problem_edit_proposals"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','applied','rejected','withdrawn')",
            name="status_valid",
        ),
        CheckConstraint(
            "proposal_type IN ('statement','limits','tags','testdata_note','general')",
            name="proposal_type_valid",
        ),
        Index("ix_problem_edit_proposals_status_created_at", "status", "created_at"),
        Index("ix_problem_edit_proposals_problem_id_status", "problem_id", "status"),
        Index(
            "ix_problem_edit_proposals_origin_org_id_created_at",
            "origin_org_id",
            sa.desc("created_at"),
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        nullable=False,
    )
    origin_org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    proposed_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    proposal_type: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(String(255), nullable=False)
    patch_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    reviewed_by: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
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

    problem: Mapped[Problem] = relationship("Problem")
    origin_org: Mapped[Organization] = relationship("Organization")
    proposer: Mapped[User] = relationship("User", foreign_keys=[proposed_by])
    reviewer: Mapped[User | None] = relationship("User", foreign_keys=[reviewed_by])


class DataIssueReport(Base):
    __tablename__ = "data_issue_reports"
    __table_args__ = (
        CheckConstraint(
            "reason_category IN ('wrong_output','invalid_input','time_limit','spj_needed','other')",
            name="reason_category_valid",
        ),
        CheckConstraint(
            "status IN ('open','downgraded','resolved','dismissed')",
            name="status_valid",
        ),
        Index(
            "ix_data_issue_reports_problem_bundle_status_reporter",
            "problem_id",
            "test_bundle_id",
            "status",
            "reporter_user_id",
        ),
        Index(
            "ix_data_issue_reports_status_created_at",
            "status",
            sa.desc("created_at"),
        ),
        Index(
            "ix_data_issue_reports_reporter_org_id_status",
            "reporter_org_id",
            "status",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        nullable=False,
    )
    test_bundle_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("test_bundles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    submission_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("submissions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    reporter_user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    reporter_org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    reason_category: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="open",
        server_default=text("'open'"),
    )
    resolved_by: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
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

    problem: Mapped[Problem] = relationship("Problem")
    test_bundle: Mapped[TestBundle] = relationship("TestBundle")
    submission: Mapped[Submission] = relationship("Submission")
    reporter: Mapped[User] = relationship("User", foreign_keys=[reporter_user_id])
    reporter_org: Mapped[Organization | None] = relationship("Organization")
    resolver: Mapped[User | None] = relationship("User", foreign_keys=[resolved_by])
