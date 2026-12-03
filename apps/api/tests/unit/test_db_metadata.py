from __future__ import annotations

import sys

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, MetaData, String, Table, UniqueConstraint

from app.core.config import Settings
from app.core.db import NAMING_CONVENTION, Base
from app.main import create_app
from app.models import Organization, User


def test_base_metadata_uses_adr0013_naming_convention() -> None:
    for key in ("ix", "uq", "ck", "fk", "pk"):
        assert key in Base.metadata.naming_convention
        assert Base.metadata.naming_convention[key] == NAMING_CONVENTION[key]

    isolated = MetaData(naming_convention=NAMING_CONVENTION)
    parent = Table("orgs", isolated, Column("id", Integer, primary_key=True))
    child = Table(
        "members",
        isolated,
        Column("id", Integer, primary_key=True),
        Column("org_id", Integer, ForeignKey("orgs.id"), nullable=False),
        Column("slug", String(64), nullable=False),
        Column("status", String(32), nullable=False),
        UniqueConstraint("org_id", "slug"),
        CheckConstraint("status IN ('active','disabled')", name="status_valid"),
        Index(None, "org_id", "status"),
    )

    assert parent.primary_key.name == "pk_orgs"
    assert child.primary_key.name == "pk_members"
    fk_names = {fk.name for fk in child.foreign_key_constraints}
    assert fk_names == {"fk_members_org_id_orgs"}
    uq_names = {c.name for c in child.constraints if isinstance(c, UniqueConstraint)}
    assert uq_names == {"uq_members_org_id_slug"}
    ck_names = {c.name for c in child.constraints if isinstance(c, CheckConstraint)}
    assert ck_names == {"ck_members_status_valid"}
    ix_names = {ix.name for ix in child.indexes}
    assert ix_names == {"ix_members_org_id_status"}


def test_create_app_does_not_import_alembic(sample_settings: Settings) -> None:
    alembic_modules_before = {name for name in sys.modules if name == "alembic" or name.startswith("alembic.")}
    app = create_app(sample_settings)
    assert app is not None
    alembic_modules_after = {name for name in sys.modules if name == "alembic" or name.startswith("alembic.")}
    assert alembic_modules_after == alembic_modules_before


def test_org_and_user_models_registered_with_expected_constraints() -> None:
    assert "organizations" in Base.metadata.tables
    assert "users" in Base.metadata.tables

    orgs = Organization.__table__
    users = User.__table__

    assert orgs.primary_key.name == "pk_organizations"
    assert {c.name for c in orgs.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_organizations_slug"
    }
    assert {c.name for c in orgs.constraints if isinstance(c, CheckConstraint)} == {
        "ck_organizations_status_valid"
    }

    assert users.primary_key.name == "pk_users"
    assert {fk.name for fk in users.foreign_key_constraints} == {
        "fk_users_org_id_organizations"
    }
    assert {c.name for c in users.constraints if isinstance(c, UniqueConstraint)} == {
        "uq_users_username"
    }
    assert {c.name for c in users.constraints if isinstance(c, CheckConstraint)} == {
        "ck_users_role_valid",
        "ck_users_status_valid",
        "ck_users_super_admin_org_scope",
    }
    assert {ix.name for ix in users.indexes} == {
        "ix_users_org_id",
        "ix_users_org_id_role_status",
    }
