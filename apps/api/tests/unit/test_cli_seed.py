from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.cli import SeedHook, SeedHookResult, run_seed
from app.core.config import Settings
from app.models import Base, Organization, TopicTag, User
from app.modules.auth.passwords import hash_password, verify_password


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


def test_seed_bootstrap_super_admin_is_idempotent(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in base_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("BOOTSTRAP_SUPER_ADMIN_USERNAME", "rootadmin")
    monkeypatch.setenv("BOOTSTRAP_SUPER_ADMIN_DISPLAY_NAME", "Root Admin")
    monkeypatch.setenv("BOOTSTRAP_SUPER_ADMIN_PASSWORD", "BootstrapPass#2026")
    monkeypatch.setenv("BOOTSTRAP_SUPER_ADMIN_MUST_CHANGE_PASSWORD", "true")

    settings = Settings()
    engine = create_engine("sqlite:///:memory:")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261203_0002')"))

        first = run_seed(engine, settings)
        second = run_seed(engine, settings)

        assert [(r.name, r.status) for r in first] == [
            ("alembic_baseline_check", "unchanged"),
            ("bootstrap_super_admin", "applied"),
            ("topic_tags", "applied"),
        ]
        assert [(r.name, r.status) for r in second] == [
            ("alembic_baseline_check", "unchanged"),
            ("bootstrap_super_admin", "unchanged"),
            ("topic_tags", "unchanged"),
        ]

        with Session(engine) as session:
            users = session.execute(select(User)).scalars().all()
            assert len(users) == 1
            admin = users[0]
            assert admin.username == "rootadmin"
            assert admin.display_name == "Root Admin"
            assert admin.role == "super_admin"
            assert admin.org_id is None
            assert admin.status == "active"
            assert admin.must_change_password is True
            assert verify_password("BootstrapPass#2026", admin.password_hash) is True

            tags = session.execute(select(TopicTag)).scalars().all()
            categories = [t for t in tags if t.parent_id is None]
            children = [t for t in tags if t.parent_id is not None]
            assert len(categories) >= 5
            assert len(children) >= 20
            slugs = {t.slug for t in tags}
            assert {"dynamic-programming", "graph-theory", "data-structures", "segment-tree", "shortest-path"} <= slugs
    finally:
        engine.dispose()


def test_seed_bootstrap_super_admin_requires_password_on_first_run(
    sample_settings: Settings,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261203_0002')"))

        with pytest.raises(RuntimeError, match="BOOTSTRAP_SUPER_ADMIN_PASSWORD"):
            run_seed(engine, sample_settings)
    finally:
        engine.dispose()


def test_seed_bootstrap_super_admin_rejects_non_super_admin_collision(
    base_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in base_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("BOOTSTRAP_SUPER_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("BOOTSTRAP_SUPER_ADMIN_PASSWORD", "BootstrapPass#2026")
    settings = Settings()

    engine = create_engine("sqlite:///:memory:")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261203_0002')"))
        with Session(engine) as session:
            org = Organization(name="Org One", slug="org-one")
            session.add(org)
            session.flush()
            session.add(
                User(
                    org_id=org.id,
                    username="admin",
                    display_name="Student Admin",
                    password_hash=hash_password("StudentPass#123"),
                    role="student",
                    status="active",
                )
            )
            session.commit()

        with pytest.raises(RuntimeError, match="non-super_admin"):
            run_seed(engine, settings)
    finally:
        engine.dispose()
