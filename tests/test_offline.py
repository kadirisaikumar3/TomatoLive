"""Configuration and static release checks requiring neither Docker nor a live DB."""
from io import StringIO

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError

import app.models
from app.core.config import Settings
from app.core.db import Base


def test_migration_dependency_order():
    buffer = StringIO()
    config = Config("alembic.ini", output_buffer=buffer)
    command.upgrade(config, "head", sql=True)
    upgrade = buffer.getvalue()
    for table in Base.metadata.tables:
        assert f"CREATE TABLE {table} (" in upgrade
    buffer.seek(0)
    buffer.truncate()
    command.downgrade(config, "head:base", sql=True)
    downgrade = buffer.getvalue()
    for target, name in [("assignments", "fk_slot_active_assignment"),
                         ("offers", "fk_slot_pending_offer")]:
        assert upgrade.index("CREATE TABLE rider_slots") < upgrade.index(f"CREATE TABLE {target}")
        assert upgrade.index(f"CREATE TABLE {target}") < upgrade.index(f"ADD CONSTRAINT {name}")
        assert downgrade.index(f"DROP CONSTRAINT {name}") < downgrade.index(f"DROP TABLE {target}")
        assert downgrade.index(f"DROP TABLE {target}") < downgrade.index("DROP TABLE rider_slots")


@pytest.mark.parametrize("ttl", [0, 59, 86401])
def test_ttl_limits(ttl):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_access_ttl_seconds=ttl)


def test_secret_separation_and_redaction():
    settings = Settings(_env_file=None)
    assert settings.jwt_secret_key.get_secret_value() not in repr(settings)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key=settings.postgres_password)


def test_evaluation_defaults(monkeypatch):
    monkeypatch.delenv("ENABLE_EVAL_ENDPOINTS")
    monkeypatch.delenv("JWT_SECRET_KEY")
    assert not Settings(_env_file=None).enable_eval_endpoints
    with pytest.raises(ValidationError):
        Settings(_env_file=None, enable_eval_endpoints=True)
