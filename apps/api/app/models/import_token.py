from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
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
from app.models.problem import CHAR_64, MYSQL_TABLE_OPTIONS


class ImportApiToken(Base):
    __tablename__ = "import_api_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash"),
        CheckConstraint("scope = 'problems:import'", name="scope_valid"),
        CheckConstraint(
            "default_visibility IN ('platform_public','org_only','private')",
            name="default_visibility_valid",
        ),
        Index(None, "org_id", "revoked_at"),
        Index(None, "created_by"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_by: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(CHAR_64, nullable=False)
    scope: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="problems:import",
        server_default=text("'problems:import'"),
    )
    default_visibility: Mapped[str] = mapped_column(String(32), nullable=False)
    expires_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    last_used_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DATETIME_UTC_MS, nullable=True)
    revoked_by: Mapped[int | None] = mapped_column(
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

    organization: Mapped[Organization | None] = relationship("Organization")
    creator: Mapped[User] = relationship("User", foreign_keys=[created_by])
    revoker: Mapped[User | None] = relationship("User", foreign_keys=[revoked_by])
