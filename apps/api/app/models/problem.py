from __future__ import annotations

import datetime as dt
from typing import Any

import sqlalchemy as sa
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql.expression import FunctionElement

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

UNSIGNED_SMALLINT = SmallInteger().with_variant(mysql.SMALLINT(unsigned=True), "mysql")
MEDIUM_TEXT = Text().with_variant(mysql.MEDIUMTEXT(), "mysql")
CHAR_36 = String(36).with_variant(mysql.CHAR(36), "mysql")
CHAR_64 = String(64).with_variant(mysql.CHAR(64), "mysql")


class EmptyJsonArray(FunctionElement):
    type = JSON()
    inherit_cache = True


@compiles(EmptyJsonArray, "mysql")
def _compile_empty_json_array_mysql(
    _element: EmptyJsonArray, _compiler: object, **_kw: object
) -> str:
    return "(JSON_ARRAY())"


@compiles(EmptyJsonArray)
def _compile_empty_json_array_default(
    _element: EmptyJsonArray, _compiler: object, **_kw: object
) -> str:
    return "'[]'"


MYSQL_TABLE_OPTIONS: dict[str, str] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}


class Problem(Base):
    __tablename__ = "problems"
    __table_args__ = (
        UniqueConstraint("problem_code"),
        UniqueConstraint("dedup_scope_org_id", "source_platform", "external_id"),
        CheckConstraint(
            "visibility IN ('private','org_only','platform_public')",
            name="visibility_valid",
        ),
        CheckConstraint(
            "status IN ('draft','published','archived')",
            name="status_valid",
        ),
        CheckConstraint(
            "difficulty IN ('easy','medium','hard')",
            name="difficulty_valid",
        ),
        Index(None, "status", "visibility", "origin_org_id", "difficulty", "id"),
        Index(None, "contest_series", "contest_year"),
        Index(None, "source_platform", "external_id"),
        Index(None, "created_by"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    problem_code: Mapped[str] = mapped_column(String(32), nullable=False)
    visibility: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="draft",
        server_default=text("'draft'"),
    )
    origin_org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source_platform: Mapped[str | None] = mapped_column(String(32), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_difficulty: Mapped[str | None] = mapped_column(String(64), nullable=True)
    difficulty: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="medium",
        server_default=text("'medium'"),
    )
    contest_series: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contest_year: Mapped[int | None] = mapped_column(UNSIGNED_SMALLINT, nullable=True)
    time_limit_ms: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=1000,
        server_default=text("1000"),
    )
    memory_limit_kb: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=262144,
        server_default=text("262144"),
    )
    strict_limits: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    language_limit_overrides_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    active_test_bundle_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey(
            "test_bundles.id",
            name="fk_problems_active_test_bundle_id_test_bundles",
            use_alter=True,
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    submission_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    accepted_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    dedup_scope_org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        Computed(
            "CASE WHEN visibility = 'platform_public' THEN 0 ELSE COALESCE(origin_org_id, 0) END",
            persisted=True,
        ),
        nullable=False,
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

    origin_org: Mapped[Organization | None] = relationship("Organization")
    creator: Mapped[User] = relationship("User")
    statements: Mapped[list[ProblemStatement]] = relationship(
        "ProblemStatement",
        back_populates="problem",
        cascade="all, delete-orphan",
        order_by="ProblemStatement.id.asc()",
    )
    tag_links: Mapped[list[ProblemTopicTag]] = relationship(
        "ProblemTopicTag",
        back_populates="problem",
        cascade="all, delete-orphan",
    )
    active_test_bundle: Mapped[TestBundle | None] = relationship(
        "TestBundle",
        foreign_keys=[active_test_bundle_id],
        post_update=True,
    )


class ProblemStatement(Base):
    __tablename__ = "problem_statements"
    __table_args__ = (
        UniqueConstraint("problem_id", "lang"),
        CheckConstraint(
            "translation_source IS NULL OR translation_source IN ('ai_deepseek','manual')",
            name="translation_source_valid",
        ),
        Index(
            "ft_problem_statements_title",
            "title",
            mysql_prefix="FULLTEXT",
            mysql_with_parser="ngram",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="CASCADE"),
        nullable=False,
    )
    lang: Mapped[str] = mapped_column(String(16), nullable=False)
    is_original: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    is_stale: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    translation_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    translated_by: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description_md: Mapped[str] = mapped_column(MEDIUM_TEXT, nullable=False)
    input_format_md: Mapped[str] = mapped_column(MEDIUM_TEXT, nullable=False)
    output_format_md: Mapped[str] = mapped_column(MEDIUM_TEXT, nullable=False)
    constraints_and_hints_md: Mapped[str] = mapped_column(MEDIUM_TEXT, nullable=False)
    samples_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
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

    problem: Mapped[Problem] = relationship("Problem", back_populates="statements")
    translator: Mapped[User | None] = relationship("User", foreign_keys=[translated_by])


class TopicTag(Base):
    __tablename__ = "topic_tags"
    __table_args__ = (
        UniqueConstraint("slug"),
        Index(None, "parent_id", "sort_order", "id"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    parent_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("topic_tags.id", ondelete="RESTRICT"),
        nullable=True,
    )
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    aliases_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=EmptyJsonArray(),
    )
    sort_order: Mapped[int] = mapped_column(
        Integer,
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
    updated_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=UtcNow3(),
    )

    parent: Mapped[TopicTag | None] = relationship("TopicTag", remote_side=[id])


class ProblemTopicTag(Base):
    __tablename__ = "problem_topic_tags"
    __table_args__ = (
        Index(None, "tag_id", "problem_id"),
        MYSQL_TABLE_OPTIONS,
    )

    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tag_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("topic_tags.id", ondelete="CASCADE"),
        primary_key=True,
    )

    problem: Mapped[Problem] = relationship("Problem", back_populates="tag_links")
    tag: Mapped[TopicTag] = relationship("TopicTag")


class TestBundle(Base):
    __test__ = False
    __tablename__ = "test_bundles"
    __table_args__ = (
        UniqueConstraint("bundle_id", "version"),
        CheckConstraint(
            "checker_type IN ('standard','float_tolerance','custom_spj')",
            name="checker_type_valid",
        ),
        CheckConstraint(
            "provenance IN ('manual','imported','ai_generated')",
            name="provenance_valid",
        ),
        Index("ix_test_bundles_problem_id_version", "problem_id", sa.desc("version")),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    problem_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        nullable=False,
    )
    bundle_id: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(UNSIGNED_INT, nullable=False)
    provenance: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="manual",
        server_default=text("'manual'"),
    )
    checker_type: Mapped[str] = mapped_column(String(32), nullable=False)
    checker_config_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    testcase_count: Mapped[int] = mapped_column(UNSIGNED_INT, nullable=False)
    total_size_bytes: Mapped[int] = mapped_column(UNSIGNED_BIGINT, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(CHAR_64, nullable=False)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    uploaded_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    verified_by: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    verified_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    problem: Mapped[Problem] = relationship("Problem", foreign_keys=[problem_id])
    uploader: Mapped[User] = relationship("User", foreign_keys=[uploaded_by])
    verifier: Mapped[User | None] = relationship("User", foreign_keys=[verified_by])


class MediaAsset(Base):
    __tablename__ = "media_assets"
    __table_args__ = (
        UniqueConstraint("public_id"),
        CheckConstraint(
            "status IN ('pending','attached','deleted')",
            name="status_valid",
        ),
        CheckConstraint(
            "attached_target_type IS NULL OR attached_target_type IN ('problem','live_session','live_whiteboard_snapshot','code_template','discussion_thread','discussion_reply','template_comment')",
            name="attached_target_type_valid",
        ),
        Index(None, "status", "created_at"),
        Index(None, "problem_id"),
        Index("ix_media_assets_attached_target", "attached_target_type", "attached_target_id"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(CHAR_36, nullable=False)
    org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    uploaded_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    problem_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="SET NULL"),
        nullable=True,
    )
    attached_target_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attached_target_id: Mapped[int | None] = mapped_column(UNSIGNED_BIGINT, nullable=True)
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(UNSIGNED_INT, nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR_64, nullable=False)
    storage_rel_path: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )
    attached_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)

    organization: Mapped[Organization | None] = relationship("Organization")
    uploader: Mapped[User] = relationship("User")
    problem: Mapped[Problem | None] = relationship("Problem")
