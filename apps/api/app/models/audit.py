from __future__ import annotations

import datetime as dt
from typing import Any

import sqlalchemy as sa
from sqlalchemy import (
    JSON,
    ForeignKey,
    Index,
    String,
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
from app.models.problem import MYSQL_TABLE_OPTIONS


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_acting_org_id_created_at", "acting_org_id", sa.desc("created_at")),
        Index("ix_audit_logs_actor_user_id_created_at", "actor_user_id", sa.desc("created_at")),
        Index("ix_audit_logs_action_created_at", "action", sa.desc("created_at")),
        Index("ix_audit_logs_target_type_target_id", "target_type", "target_id"),
        MYSQL_TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    acting_org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    summary_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DATETIME_UTC_MS,
        nullable=False,
        default=utc_now,
        server_default=UtcNow3(),
    )

    actor_user: Mapped[User] = relationship("User", foreign_keys=[actor_user_id])
    acting_org: Mapped[Organization | None] = relationship(
        "Organization", foreign_keys=[acting_org_id]
    )
