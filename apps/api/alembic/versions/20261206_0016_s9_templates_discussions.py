"""Add S9 community tables (code_templates, revisions, comments, discussions, upvotes, moderation_logs).

Revision ID: 20261206_0016
Revises: 20261206_0015
Create Date: 2026-12-06 06:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261206_0016"
down_revision: str | Sequence[str] | None = "20261206_0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "code_templates",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("author_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("language", sa.String(length=32), nullable=False),
        sa.Column("code", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("notes", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column(
            "free_tags_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("(JSON_ARRAY())"),
        ),
        sa.Column(
            "free_tags_text",
            sa.String(length=255),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "visibility",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'private'"),
        ),
        sa.Column(
            "is_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("verified_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("verified_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column(
            "current_revision_no",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "upvote_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("deleted_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("deleted_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_code_templates")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_code_templates_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name=op.f("fk_code_templates_author_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["verified_by"],
            ["users.id"],
            name=op.f("fk_code_templates_verified_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["deleted_by"],
            ["users.id"],
            name=op.f("fk_code_templates_deleted_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "language IN ('cpp17','cpp20','python3','java21','go')",
            name=op.f("ck_code_templates_language_valid"),
        ),
        sa.CheckConstraint(
            "visibility IN ('org_shared','private')",
            name=op.f("ck_code_templates_visibility_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_code_templates_org_filter",
        "code_templates",
        ["org_id", "visibility", "language", "is_verified", sa.text("updated_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_code_templates_org_author",
        "code_templates",
        ["org_id", "author_id", "deleted_at", sa.text("updated_at DESC")],
        unique=False,
    )
    op.create_index(
        "ft_code_templates_search",
        "code_templates",
        ["title", "notes", "free_tags_text"],
        unique=False,
        mysql_prefix="FULLTEXT",
        mysql_with_parser="ngram",
    )

    op.create_table(
        "code_template_topic_tags",
        sa.Column("template_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("tag_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.PrimaryKeyConstraint("template_id", "tag_id", name=op.f("pk_code_template_topic_tags")),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["code_templates.id"],
            name=op.f("fk_code_template_topic_tags_template_id_code_templates"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tag_id"],
            ["topic_tags.id"],
            name=op.f("fk_code_template_topic_tags_tag_id_topic_tags"),
            ondelete="CASCADE",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_code_template_topic_tags_tag_template",
        "code_template_topic_tags",
        ["tag_id", "template_id"],
        unique=False,
    )

    op.create_table(
        "code_template_revisions",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("template_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("revision_no", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("editor_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("language", sa.String(length=32), nullable=False),
        sa.Column("code", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("notes", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("change_note", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_code_template_revisions")),
        sa.UniqueConstraint(
            "template_id",
            "revision_no",
            name="uq_code_template_revisions_template_rev",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_code_template_revisions_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["code_templates.id"],
            name=op.f("fk_code_template_revisions_template_id_code_templates"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["editor_id"],
            ["users.id"],
            name=op.f("fk_code_template_revisions_editor_id_users"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )

    op.create_table(
        "template_comments",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("template_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("author_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("root_comment_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("reply_to_user_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "upvote_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("deleted_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("deleted_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_template_comments")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_template_comments_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["code_templates.id"],
            name=op.f("fk_template_comments_template_id_code_templates"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name=op.f("fk_template_comments_author_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["root_comment_id"],
            ["template_comments.id"],
            name=op.f("fk_template_comments_root_comment_id_template_comments"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reply_to_user_id"],
            ["users.id"],
            name=op.f("fk_template_comments_reply_to_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["deleted_by"],
            ["users.id"],
            name=op.f("fk_template_comments_deleted_by_users"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_template_comments_template_root_created",
        "template_comments",
        ["template_id", "root_comment_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_template_comments_org_author",
        "template_comments",
        ["org_id", "author_id", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "discussion_threads",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("scope_type", sa.String(length=32), nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("class_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("author_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("content", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column(
            "is_pinned",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "is_locked",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("accepted_reply_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "reply_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "upvote_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "last_activity_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column("deleted_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("deleted_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discussion_threads")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_discussion_threads_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_discussion_threads_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["class_id"],
            ["classes.id"],
            name=op.f("fk_discussion_threads_class_id_classes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name=op.f("fk_discussion_threads_author_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["deleted_by"],
            ["users.id"],
            name=op.f("fk_discussion_threads_deleted_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "scope_type IN ('problem','org_forum')",
            name=op.f("ck_discussion_threads_scope_valid"),
        ),
        sa.CheckConstraint(
            "category IN ('qa','solution','share','announcement')",
            name=op.f("ck_discussion_threads_category_valid"),
        ),
        sa.CheckConstraint(
            "(scope_type = 'problem' AND problem_id IS NOT NULL AND class_id IS NULL) OR (scope_type = 'org_forum' AND problem_id IS NULL)",
            name=op.f("ck_discussion_threads_scope_problem_consistency"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_discussion_threads_org_problem_feed",
        "discussion_threads",
        [
            "org_id",
            "scope_type",
            "problem_id",
            sa.text("is_pinned DESC"),
            sa.text("last_activity_at DESC"),
        ],
        unique=False,
    )
    op.create_index(
        "ix_discussion_threads_org_forum_feed",
        "discussion_threads",
        [
            "org_id",
            "scope_type",
            "class_id",
            sa.text("is_pinned DESC"),
            sa.text("last_activity_at DESC"),
        ],
        unique=False,
    )
    op.create_index(
        "ix_discussion_threads_org_author",
        "discussion_threads",
        ["org_id", "author_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ft_discussion_threads_search",
        "discussion_threads",
        ["title", "content"],
        unique=False,
        mysql_prefix="FULLTEXT",
        mysql_with_parser="ngram",
    )

    op.create_table(
        "discussion_replies",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("thread_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("author_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("root_reply_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("reply_to_user_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "upvote_count",
            mysql.INTEGER(unsigned=True),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("deleted_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column("deleted_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.Column(
            "updated_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discussion_replies")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_discussion_replies_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["thread_id"],
            ["discussion_threads.id"],
            name=op.f("fk_discussion_replies_thread_id_discussion_threads"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name=op.f("fk_discussion_replies_author_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["root_reply_id"],
            ["discussion_replies.id"],
            name=op.f("fk_discussion_replies_root_reply_id_discussion_replies"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reply_to_user_id"],
            ["users.id"],
            name=op.f("fk_discussion_replies_reply_to_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["deleted_by"],
            ["users.id"],
            name=op.f("fk_discussion_replies_deleted_by_users"),
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_discussion_replies_thread_root_created",
        "discussion_replies",
        ["thread_id", "root_reply_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_discussion_replies_org_author",
        "discussion_replies",
        ["org_id", "author_id", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_foreign_key(
        op.f("fk_discussion_threads_accepted_reply_id_discussion_replies"),
        "discussion_threads",
        "discussion_replies",
        ["accepted_reply_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "content_upvotes",
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint(
            "target_type",
            "target_id",
            "user_id",
            name=op.f("pk_content_upvotes"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_content_upvotes_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_content_upvotes_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "target_type IN ('discussion_thread','discussion_reply','code_template','template_comment')",
            name=op.f("ck_content_upvotes_target_type_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_content_upvotes_org_user_type",
        "content_upvotes",
        ["org_id", "user_id", "target_type"],
        unique=False,
    )

    op.create_table(
        "moderation_logs",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("actor_user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("action", sa.String(length=48), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column(
            "metadata_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("(JSON_OBJECT())"),
        ),
        sa.Column(
            "created_at",
            mysql.DATETIME(fsp=3),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(3)"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_moderation_logs")),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_moderation_logs_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_moderation_logs_actor_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "target_type IN ('discussion_thread','discussion_reply','code_template','template_comment')",
            name=op.f("ck_moderation_logs_target_type_valid"),
        ),
        sa.CheckConstraint(
            "action IN ('delete_thread','restore_thread','lock_thread','unlock_thread','pin_thread','unpin_thread','accept_reply','clear_accepted_reply','delete_reply','restore_reply','delete_template','restore_template','verify_template','unverify_template','demote_template_private','delete_template_comment','restore_template_comment')",
            name=op.f("ck_moderation_logs_action_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_moderation_logs_org_created",
        "moderation_logs",
        ["org_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_moderation_logs_target",
        "moderation_logs",
        ["org_id", "target_type", "target_id", sa.text("created_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_discussion_threads_accepted_reply_id_discussion_replies"),
        "discussion_threads",
        type_="foreignkey",
    )
    op.drop_table("moderation_logs")
    op.drop_table("content_upvotes")
    op.drop_table("discussion_replies")
    op.drop_table("discussion_threads")
    op.drop_table("template_comments")
    op.drop_table("code_template_revisions")
    op.drop_table("code_template_topic_tags")
    op.drop_table("code_templates")
