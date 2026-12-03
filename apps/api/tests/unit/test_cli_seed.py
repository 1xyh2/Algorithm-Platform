from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.cli import SeedHook, SeedHookResult, run_seed
from app.core.config import Settings


def test_run_seed_requires_alembic_version_table(sample_settings: Settings) -> None:
    engine = create_engine("sqlite:///:memory:")
    try:
        with pytest.raises(RuntimeError, match="alembic_version"):
            run_seed(engine, sample_settings)
    finally:
        engine.dispose()


def test_run_seed_requires_non_empty_alembic_version(sample_settings: Settings) -> None:
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        with pytest.raises(RuntimeError, match="alembic upgrade head"):
            run_seed(engine, sample_settings)
    finally:
        engine.dispose()


def test_run_seed_executes_hooks_idempotently(sample_settings: Settings) -> None:
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261203_0001')"))
            conn.execute(text("CREATE TABLE seed_kv (k VARCHAR(64) PRIMARY KEY, v VARCHAR(64) NOT NULL)"))

        def seed_marker(session: Session, _settings: Settings) -> SeedHookResult:
            existing = session.execute(text("SELECT v FROM seed_kv WHERE k = 'boot'")).scalar()
            if existing is not None:
                return SeedHookResult(name="marker", status="unchanged", detail="already present")
            session.execute(text("INSERT INTO seed_kv (k, v) VALUES ('boot', 'ok')"))
            return SeedHookResult(name="marker", status="applied", detail="inserted")

        hooks = [SeedHook(name="marker", run=seed_marker)]
        first = run_seed(engine, sample_settings, hooks=hooks)
        second = run_seed(engine, sample_settings, hooks=hooks)

        assert [r.status for r in first] == ["applied"]
        assert [r.status for r in second] == ["unchanged"]
        with engine.connect() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM seed_kv WHERE k = 'boot'")).scalar()
            assert count == 1
    finally:
        engine.dispose()
