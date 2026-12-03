from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import MetaData, create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import Settings

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def create_db_engine(settings: Settings) -> Engine:
    url = settings.sqlalchemy_url()
    connect_args: dict[str, object] = {}
    if url.drivername.startswith("mysql+pymysql"):
        connect_timeout = max(1, int(round(settings.db_connect_timeout_seconds)))
        connect_args = {
            "connect_timeout": connect_timeout,
            "charset": "utf8mb4",
        }
    return create_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=settings.db_pool_recycle,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args=connect_args,
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db(request: Request) -> Iterator[Session]:
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def check_mysql(engine: Engine) -> None:
    with engine.connect() as conn:
        result = conn.execute(text("SELECT /*+ MAX_EXECUTION_TIME(2000) */ 1")).scalar()
        if result != 1:
            raise RuntimeError(f"unexpected mysql probe result: {result!r}")
