from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql.expression import FunctionElement

from app.core.db import Base


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


class UtcNow3(FunctionElement):
    type = DateTime()
    inherit_cache = True


@compiles(UtcNow3, "mysql")
def _compile_utc_now_mysql(_element: UtcNow3, _compiler: object, **_kw: object) -> str:
    return "CURRENT_TIMESTAMP(3)"


@compiles(UtcNow3)
def _compile_utc_now_default(_element: UtcNow3, _compiler: object, **_kw: object) -> str:
    return "CURRENT_TIMESTAMP"


PK_BIGINT = (
    BigInteger()
    .with_variant(mysql.BIGINT(unsigned=True), "mysql")
    .with_variant(Integer(), "sqlite")
)
UNSIGNED_BIGINT = BigInteger().with_variant(mysql.BIGINT(unsigned=True), "mysql")
UNSIGNED_INT = Integer().with_variant(mysql.INTEGER(unsigned=True), "mysql")
DATETIME_UTC_MS = DateTime(timezone=False).with_variant(mysql.DATETIME(fsp=3), "mysql")


class Organization(Base):
    __tablename__ = "organizations"
    __table_args__ = (
        UniqueConstraint("slug"),
        CheckConstraint("status IN ('active','suspended','archived')", name="status_valid"),
        {
            "mysql_engine": "InnoDB",
            "mysql_charset": "utf8mb4",
            "mysql_collate": "utf8mb4_0900_ai_ci",
        },
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Asia/Shanghai",
        server_default=text("'Asia/Shanghai'"),
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="active",
        server_default=text("'active'"),
    )
    max_students: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    max_teachers: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    max_classes: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    max_storage_bytes: Mapped[int | None] = mapped_column(UNSIGNED_BIGINT, nullable=True)
    max_daily_judge_submissions: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    max_concurrent_submissions: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    max_low_inflight: Mapped[int | None] = mapped_column(UNSIGNED_INT, nullable=True)
    storage_used_bytes: Mapped[int] = mapped_column(
        UNSIGNED_BIGINT,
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

    users: Mapped[list[User]] = relationship("User", back_populates="organization")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("username"),
        CheckConstraint(
            "role IN ('super_admin','org_admin','teacher','student')",
            name="role_valid",
        ),
        CheckConstraint("status IN ('active','disabled')", name="status_valid"),
        CheckConstraint(
            "(role = 'super_admin' AND org_id IS NULL) OR (role <> 'super_admin' AND org_id IS NOT NULL)",
            name="super_admin_org_scope",
        ),
        Index(None, "org_id"),
        Index(None, "org_id", "role", "status"),
        {
            "mysql_engine": "InnoDB",
            "mysql_charset": "utf8mb4",
            "mysql_collate": "utf8mb4_0900_ai_ci",
        },
    )

    id: Mapped[int] = mapped_column(PK_BIGINT, primary_key=True, autoincrement=True)
    org_id: Mapped[int | None] = mapped_column(
        UNSIGNED_BIGINT,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="active",
        server_default=text("'active'"),
    )
    must_change_password: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    preferred_language: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="cpp20",
        server_default=text("'cpp20'"),
    )
    bio: Mapped[str | None] = mapped_column(String(200), nullable=True)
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

    organization: Mapped[Organization | None] = relationship("Organization", back_populates="users")
