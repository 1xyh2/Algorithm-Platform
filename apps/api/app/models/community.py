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
from app.models.classroom import Classroom
from app.models.contest import EmptyJsonObject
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
    MEDIUM_TEXT,
    MYSQL_TABLE_OPTIONS,
    EmptyJsonArray,
    Problem,
    TopicTag,
)

CODE_TEMPLATE_LANGUAGES: tuple[str, ...] = ("cpp17", "cpp20", "python3", "java21", "go")
CODE_TEMPLATE_VISIBILITIES: tuple[str, ...] = ("org_shared", "private")
DISCUSSION_SCOPE_TYPES: tuple[str, ...] = ("problem", "org_forum")
DISCUSSION_CATEGORIES: tuple[str, ...] = ("qa", "solution", "share", "announcement")
CONTENT_UPVOTE_TARGET_TYPES: tuple[str, ...] = (
    "discussion_thread",
    "discussion_reply",
    "code_template",
    "template_comment",
)
MODERATION_TARGET_TYPES: tuple[str, ...] = CONTENT_UPVOTE_TARGET_TYPES
MODERATION_ACTIONS: tuple[str, ...] = (
    "delete_thread",
    "restore_thread",
    "lock_thread",
    "unlock_thread",
    "pin_thread",
    "unpin_thread",
    "accept_reply",
    "clear_accepted_reply",
    "delete_reply",
    "restore_reply",
    "delete_template",
    "restore_template",
    "verify_template",
    "unverify_template",
    "demote_template_private",
    "delete_template_comment",
    "restore_template_comment",
)


class CodeTemplate(Base):
    __tablename__ = "code_templates"
    __table_args__ = (
        CheckConstraint(
            "language IN ('cpp17','cpp20','python3','java21','go')",
            name="language_valid",
        ),
        CheckConstraint(
            "visibility IN ('org_shared','private')",
            name="visibility_valid",
        ),
        Index(
            "ix_code_templates_org_filter",
            "org_id",
            "visibility",
            "language",
            "is_verified",
            sa.desc("updated_at"),
        ),
        Index(
            "ix_code_templates_org_author",
            "org_id",
            "author_id",
            "deleted_at",
            sa.desc("updated_at"),
        ),
        Index(
            "ft_code_templates_search",
            "title",
            "notes",
            "free_tags_text",
            mysql_prefix="FULLTEXT",
            mysql_with_parser="ngram",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    author_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    code: Mapped[str] = mapped_column(MEDIUM_TEXT, nullable=False)
    notes: Mapped[str | None] = mapped_column(MEDIUM_TEXT, nullable=True)
    free_tags_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=EmptyJsonArray(),
    )
    free_tags_text: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="",
        server_default=text("''"),
    )
    visibility: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="private",
        server_default=text("'private'"),
    )
    is_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    verified_by: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    verified_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    current_revision_no: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    upvote_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    deleted_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    deleted_by: Mapped[int | None] = mapped_column(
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
    author: Mapped[User] = relationship("User", foreign_keys=[author_id])
    verifier: Mapped[User | None] = relationship("User", foreign_keys=[verified_by])
    deleter: Mapped[User | None] = relationship("User", foreign_keys=[deleted_by])
    tag_links: Mapped[list[CodeTemplateTopicTag]] = relationship(
        "CodeTemplateTopicTag",
        back_populates="template",
        cascade="all, delete-orphan",
    )
    revisions: Mapped[list[CodeTemplateRevision]] = relationship(
        "CodeTemplateRevision",
        back_populates="template",
        cascade="all, delete-orphan",
        order_by="CodeTemplateRevision.revision_no.desc()",
    )


class CodeTemplateTopicTag(Base):
    __tablename__ = "code_template_topic_tags"
    __table_args__ = (
        Index("ix_code_template_topic_tags_tag_template", "tag_id", "template_id"),
        MYSQL_TABLE_OPTIONS,
    )

    template_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("code_templates.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tag_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("topic_tags.id", ondelete="CASCADE"),
        primary_key=True,
    )

    template: Mapped[CodeTemplate] = relationship("CodeTemplate", back_populates="tag_links")
    tag: Mapped[TopicTag] = relationship("TopicTag")


class CodeTemplateRevision(Base):
    __tablename__ = "code_template_revisions"
    __table_args__ = (
        UniqueConstraint(
            "template_id",
            "revision_no",
            name="uq_code_template_revisions_template_rev",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    template_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("code_templates.id", ondelete="CASCADE"),
        nullable=False,
    )
    revision_no: Mapped[int] = mapped_column(UNSIGNED_INT, nullable=False)
    editor_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    code: Mapped[str] = mapped_column(MEDIUM_TEXT, nullable=False)
    notes: Mapped[str | None] = mapped_column(MEDIUM_TEXT, nullable=True)
    change_note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    organization: Mapped[Organization] = relationship("Organization")
    template: Mapped[CodeTemplate] = relationship("CodeTemplate", back_populates="revisions")
    editor: Mapped[User] = relationship("User", foreign_keys=[editor_id])


class TemplateComment(Base):
    __tablename__ = "template_comments"
    __table_args__ = (
        Index(
            "ix_template_comments_template_root_created",
            "template_id",
            "root_comment_id",
            "created_at",
        ),
        Index(
            "ix_template_comments_org_author",
            "org_id",
            "author_id",
            sa.desc("created_at"),
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    template_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("code_templates.id", ondelete="RESTRICT"),
        nullable=False,
    )
    author_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    root_comment_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("template_comments.id", ondelete="RESTRICT"),
        nullable=True,
    )
    reply_to_user_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    upvote_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    deleted_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    deleted_by: Mapped[int | None] = mapped_column(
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
    template: Mapped[CodeTemplate] = relationship("CodeTemplate")
    author: Mapped[User] = relationship("User", foreign_keys=[author_id])
    root_comment: Mapped[TemplateComment | None] = relationship(
        "TemplateComment",
        remote_side=[id],
        foreign_keys=[root_comment_id],
    )
    reply_to_user: Mapped[User | None] = relationship("User", foreign_keys=[reply_to_user_id])
    deleter: Mapped[User | None] = relationship("User", foreign_keys=[deleted_by])


class DiscussionThread(Base):
    __tablename__ = "discussion_threads"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('problem','org_forum')",
            name="scope_valid",
        ),
        CheckConstraint(
            "category IN ('qa','solution','share','announcement')",
            name="category_valid",
        ),
        CheckConstraint(
            "(scope_type = 'problem' AND problem_id IS NOT NULL AND class_id IS NULL) OR (scope_type = 'org_forum' AND problem_id IS NULL)",
            name="scope_problem_consistency",
        ),
        Index(
            "ix_discussion_threads_org_problem_feed",
            "org_id",
            "scope_type",
            "problem_id",
            sa.desc("is_pinned"),
            sa.desc("last_activity_at"),
        ),
        Index(
            "ix_discussion_threads_org_forum_feed",
            "org_id",
            "scope_type",
            "class_id",
            sa.desc("is_pinned"),
            sa.desc("last_activity_at"),
        ),
        Index(
            "ix_discussion_threads_org_author",
            "org_id",
            "author_id",
            sa.desc("created_at"),
        ),
        Index(
            "ft_discussion_threads_search",
            "title",
            "content",
            mysql_prefix="FULLTEXT",
            mysql_with_parser="ngram",
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    scope_type: Mapped[str] = mapped_column(String(32), nullable=False)
    problem_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("problems.id", ondelete="RESTRICT"),
        nullable=True,
    )
    class_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("classes.id", ondelete="RESTRICT"),
        nullable=True,
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    author_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(MEDIUM_TEXT, nullable=False)
    is_pinned: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    is_locked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    accepted_reply_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey(
            "discussion_replies.id",
            name="fk_discussion_threads_accepted_reply_id_discussion_replies",
            use_alter=True,
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    reply_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    upvote_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    last_activity_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )
    deleted_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    deleted_by: Mapped[int | None] = mapped_column(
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
    problem: Mapped[Problem | None] = relationship("Problem")
    classroom: Mapped[Classroom | None] = relationship("Classroom")
    author: Mapped[User] = relationship("User", foreign_keys=[author_id])
    deleter: Mapped[User | None] = relationship("User", foreign_keys=[deleted_by])
    accepted_reply: Mapped[DiscussionReply | None] = relationship(
        "DiscussionReply",
        foreign_keys=[accepted_reply_id],
        post_update=True,
    )


class DiscussionReply(Base):
    __tablename__ = "discussion_replies"
    __table_args__ = (
        Index(
            "ix_discussion_replies_thread_root_created",
            "thread_id",
            "root_reply_id",
            "created_at",
        ),
        Index(
            "ix_discussion_replies_org_author",
            "org_id",
            "author_id",
            sa.desc("created_at"),
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    thread_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("discussion_threads.id", ondelete="RESTRICT"),
        nullable=False,
    )
    author_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    root_reply_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("discussion_replies.id", ondelete="RESTRICT"),
        nullable=True,
    )
    reply_to_user_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    upvote_count: Mapped[int] = mapped_column(
        UNSIGNED_INT,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    deleted_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    deleted_by: Mapped[int | None] = mapped_column(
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
    thread: Mapped[DiscussionThread] = relationship(
        "DiscussionThread",
        foreign_keys=[thread_id],
    )
    author: Mapped[User] = relationship("User", foreign_keys=[author_id])
    root_reply: Mapped[DiscussionReply | None] = relationship(
        "DiscussionReply",
        remote_side=[id],
        foreign_keys=[root_reply_id],
    )
    reply_to_user: Mapped[User | None] = relationship("User", foreign_keys=[reply_to_user_id])
    deleter: Mapped[User | None] = relationship("User", foreign_keys=[deleted_by])


class ContentUpvote(Base):
    __tablename__ = "content_upvotes"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('discussion_thread','discussion_reply','code_template','template_comment')",
            name="target_type_valid",
        ),
        Index("ix_content_upvotes_org_user_type", "org_id", "user_id", "target_type"),
        MYSQL_TABLE_OPTIONS,
    )

    target_type: Mapped[str] = mapped_column(String(32), primary_key=True)
    target_id: Mapped[int] = mapped_column(UNSIGNED_BIGINT, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="CASCADE"),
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

    organization: Mapped[Organization] = relationship("Organization")
    user: Mapped[User] = relationship("User")


class ModerationLog(Base):
    __tablename__ = "moderation_logs"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('discussion_thread','discussion_reply','code_template','template_comment')",
            name="target_type_valid",
        ),
        CheckConstraint(
            "action IN ('delete_thread','restore_thread','lock_thread','unlock_thread','pin_thread','unpin_thread','accept_reply','clear_accepted_reply','delete_reply','restore_reply','delete_template','restore_template','verify_template','unverify_template','demote_template_private','delete_template_comment','restore_template_comment')",
            name="action_valid",
        ),
        Index("ix_moderation_logs_org_created", "org_id", sa.desc("created_at")),
        Index(
            "ix_moderation_logs_target",
            "org_id",
            "target_type",
            "target_id",
            sa.desc("created_at"),
        ),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(48), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[int] = mapped_column(UNSIGNED_BIGINT, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        server_default=EmptyJsonObject(),
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    organization: Mapped[Organization] = relationship("Organization")
    actor_user: Mapped[User] = relationship("User", foreign_keys=[actor_user_id])
