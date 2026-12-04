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
    Organization,
    User,
    UtcNow3,
    utc_now,
)
from app.models.problem import CHAR_36, CHAR_64, MYSQL_TABLE_OPTIONS


class OrgExport(Base):
    __tablename__ = "org_exports"
    __table_args__ = (
        UniqueConstraint("public_id"),
        CheckConstraint(
            "status IN ('queued','running','ready','failed','expired')",
            name="status_valid",
        ),
        Index("ix_org_exports_org_id_created_at", "org_id", sa.desc("created_at")),
        Index("ix_org_exports_status_expires_at", "status", "expires_at"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(CHAR_36, nullable=False)
    org_id: Mapped[int] = mapped_column(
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
        default="queued",
        server_default=text("'queued'"),
    )
    file_rel_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(UNSIGNED_BIGINT, nullable=True)
    sha256: Mapped[str | None] = mapped_column(CHAR_64, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    started_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    organization: Mapped[Organization] = relationship("Organization", foreign_keys=[org_id])
    requester: Mapped[User] = relationship("User", foreign_keys=[requested_by])
