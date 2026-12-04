from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from sqlalchemy import (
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
from app.models.problem import (
    CHAR_36,
    MEDIUM_TEXT,
    MYSQL_TABLE_OPTIONS,
    Problem,
    TestBundle,
)


TESTCASE_GEN_RUNNING_STATUSES: frozenset[str] = frozenset(
    {
        "analyzing",
        "generating_solution",
        "verifying_samples",
        "generating_inputs",
        "cross_checking",
        "generating_outputs",
        "materializing",
    }
)


class TestcaseGenJob(Base):
    __test__ = False
    __tablename__ = "testcase_gen_jobs"
    __table_args__ = (
        UniqueConstraint("job_uuid"),
        CheckConstraint(
            "mode IN ('ai_auto','manual_generator','manual_inputs')",
            name="mode_valid",
        ),
        CheckConstraint(
            "status IN ('queued','analyzing','generating_solution','verifying_samples',"
            "'generating_inputs','cross_checking','generating_outputs','materializing',"
            "'succeeded','halted_spj_required','failed','cancelled')",
            name="status_valid",
        ),
        Index(None, "status", "created_at"),
        Index(None, "org_id", "status"),
        Index(
            "ix_testcase_gen_jobs_problem_id_created_at",
            "problem_id",
            sa.desc("created_at"),
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    job_uuid: Mapped[str] = mapped_column(CHAR_36, nullable=False)
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        nullable=False,
    )
    org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    triggered_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="queued",
        server_default=text("'queued'"),
    )
    target_case_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=20,
        server_default=text("20"),
    )
    repair_attempts: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    judge_batch_job_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    result_bundle_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("test_bundles.id", ondelete="RESTRICT"),
        nullable=True,
    )
    generator_code: Mapped[str | None] = mapped_column(MEDIUM_TEXT, nullable=True)
    generator_lang: Mapped[str | None] = mapped_column(String(32), nullable=True)
    solution_code: Mapped[str | None] = mapped_column(MEDIUM_TEXT, nullable=True)
    solution_lang: Mapped[str | None] = mapped_column(String(32), nullable=True)
    brute_force_code: Mapped[str | None] = mapped_column(MEDIUM_TEXT, nullable=True)
    brute_force_lang: Mapped[str | None] = mapped_column(String(32), nullable=True)
    staging_rel_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    diagnostic_log: Mapped[str | None] = mapped_column(MEDIUM_TEXT, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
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
    organization: Mapped[Organization | None] = relationship("Organization")
    trigger_user: Mapped[User] = relationship("User", foreign_keys=[triggered_by])
    result_bundle: Mapped[TestBundle | None] = relationship("TestBundle")
