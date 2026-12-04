"""Add S6 problem governance tables (promotion_requests, problem_edit_proposals, data_issue_reports).

Revision ID: 20261204_0012
Revises: 20261204_0011
Create Date: 2026-12-04 15:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "20261204_0012"
down_revision: str | Sequence[str] | None = "20261204_0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "promotion_requests",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("origin_org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("requested_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("request_note", sa.Text(), nullable=True),
        sa.Column("reviewed_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("reviewed_at", mysql.DATETIME(fsp=3), nullable=True),
        sa.Column(
            "pending_flag",
            mysql.TINYINT(unsigned=True),
            sa.Computed("IF(status = 'pending', 1, NULL)", persisted=True),
            nullable=True,
        ),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_promotion_requests")),
        sa.UniqueConstraint(
            "problem_id",
            "pending_flag",
            name=op.f("uq_promotion_requests_problem_id_pending_flag"),
        ),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_promotion_requests_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["origin_org_id"],
            ["organizations.id"],
            name=op.f("fk_promotion_requests_origin_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_promotion_requests_requested_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name=op.f("fk_promotion_requests_reviewed_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('pending','approved','rejected','withdrawn')",
            name=op.f("ck_promotion_requests_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_promotion_requests_status_created_at",
        "promotion_requests",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_promotion_requests_origin_org_id_status_created_at",
        "promotion_requests",
        ["origin_org_id", "status", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "problem_edit_proposals",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("origin_org_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("proposed_by", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("proposal_type", sa.String(length=32), nullable=False),
        sa.Column("summary", sa.String(length=255), nullable=False),
        sa.Column("patch_json", sa.JSON(), nullable=False),
        sa.Column("reviewed_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("reviewed_at", mysql.DATETIME(fsp=3), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_problem_edit_proposals")),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_problem_edit_proposals_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["origin_org_id"],
            ["organizations.id"],
            name=op.f("fk_problem_edit_proposals_origin_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["proposed_by"],
            ["users.id"],
            name=op.f("fk_problem_edit_proposals_proposed_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name=op.f("fk_problem_edit_proposals_reviewed_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('pending','applied','rejected','withdrawn')",
            name=op.f("ck_problem_edit_proposals_status_valid"),
        ),
        sa.CheckConstraint(
            "proposal_type IN ('statement','limits','tags','testdata_note','general')",
            name=op.f("ck_problem_edit_proposals_proposal_type_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_problem_edit_proposals_status_created_at",
        "problem_edit_proposals",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_problem_edit_proposals_problem_id_status",
        "problem_edit_proposals",
        ["problem_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_problem_edit_proposals_origin_org_id_created_at",
        "problem_edit_proposals",
        ["origin_org_id", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "data_issue_reports",
        sa.Column("id", mysql.BIGINT(unsigned=True), autoincrement=True, nullable=False),
        sa.Column("problem_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("test_bundle_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("submission_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("reporter_user_id", mysql.BIGINT(unsigned=True), nullable=False),
        sa.Column("reporter_org_id", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("reason_category", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'open'"),
        ),
        sa.Column("resolved_by", mysql.BIGINT(unsigned=True), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("resolved_at", mysql.DATETIME(fsp=3), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_issue_reports")),
        sa.ForeignKeyConstraint(
            ["problem_id"],
            ["problems.id"],
            name=op.f("fk_data_issue_reports_problem_id_problems"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["test_bundle_id"],
            ["test_bundles.id"],
            name=op.f("fk_data_issue_reports_test_bundle_id_test_bundles"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["submissions.id"],
            name=op.f("fk_data_issue_reports_submission_id_submissions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reporter_user_id"],
            ["users.id"],
            name=op.f("fk_data_issue_reports_reporter_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reporter_org_id"],
            ["organizations.id"],
            name=op.f("fk_data_issue_reports_reporter_org_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["resolved_by"],
            ["users.id"],
            name=op.f("fk_data_issue_reports_resolved_by_users"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "reason_category IN ('wrong_output','invalid_input','time_limit','spj_needed','other')",
            name=op.f("ck_data_issue_reports_reason_category_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('open','downgraded','resolved','dismissed')",
            name=op.f("ck_data_issue_reports_status_valid"),
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_ai_ci",
    )
    op.create_index(
        "ix_data_issue_reports_problem_bundle_status_reporter",
        "data_issue_reports",
        ["problem_id", "test_bundle_id", "status", "reporter_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_data_issue_reports_status_created_at",
        "data_issue_reports",
        ["status", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_data_issue_reports_reporter_org_id_status",
        "data_issue_reports",
        ["reporter_org_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_data_issue_reports_reporter_org_id_status", table_name="data_issue_reports")
    op.drop_index("ix_data_issue_reports_status_created_at", table_name="data_issue_reports")
    op.drop_index(
        "ix_data_issue_reports_problem_bundle_status_reporter",
        table_name="data_issue_reports",
    )
    op.drop_table("data_issue_reports")

    op.drop_index(
        "ix_problem_edit_proposals_origin_org_id_created_at",
        table_name="problem_edit_proposals",
    )
    op.drop_index(
        "ix_problem_edit_proposals_problem_id_status",
        table_name="problem_edit_proposals",
    )
    op.drop_index(
        "ix_problem_edit_proposals_status_created_at",
        table_name="problem_edit_proposals",
    )
    op.drop_table("problem_edit_proposals")

    op.drop_index(
        "ix_promotion_requests_origin_org_id_status_created_at",
        table_name="promotion_requests",
    )
    op.drop_index(
        "ix_promotion_requests_status_created_at",
        table_name="promotion_requests",
    )
    op.drop_table("promotion_requests")
