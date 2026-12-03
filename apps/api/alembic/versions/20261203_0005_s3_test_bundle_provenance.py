"""Add provenance column and check constraint to test_bundles.

Revision ID: 20261203_0005
Revises: 20261203_0004
Create Date: 2026-12-03 15:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261203_0005"
down_revision: str | Sequence[str] | None = "20261203_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "test_bundles",
        sa.Column(
            "provenance",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'manual'"),
        ),
    )
    op.create_check_constraint(
        op.f("ck_test_bundles_provenance_valid"),
        "test_bundles",
        "provenance IN ('manual','imported','ai_generated')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_test_bundles_provenance_valid"),
        "test_bundles",
        type_="check",
    )
    op.drop_column("test_bundles", "provenance")
