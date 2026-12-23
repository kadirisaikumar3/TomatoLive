from contextlib import contextmanager
import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings


@contextmanager
def isolated_database():
    if any(os.getenv(k) for k in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS")):
        pytest.fail("Remove libpq connection overrides before testing")
    values = dotenv_values(".env", interpolate=False)
    settings = Settings(_env_file=None, **{
        name.lower(): values[name] for name in (
            "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER", "POSTGRES_DB", "POSTGRES_PASSWORD"
        )
    })
    if (settings.postgres_host, settings.postgres_port, settings.postgres_db) != (
        "127.0.0.1", 5433, "tomatolive"
    ):
        pytest.fail("Integration tests require the dedicated local TomatoLive database")
    engine = create_engine(settings.database_url, hide_parameters=True,
                           connect_args={"connect_timeout": 3, "options": "-c timezone=UTC"})
    schema = "test_tomatolive_" + uuid4().hex
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                info = connection.connection.driver_connection.info
                if (info.hostaddr, info.port) != ("127.0.0.1", 5433):
                    pytest.fail("Unexpected PostgreSQL address")
                if connection.exec_driver_sql("SELECT current_database()").scalar_one() != "tomatolive":
                    pytest.fail("Unexpected PostgreSQL database")
                connection.exec_driver_sql(f"CREATE SCHEMA {schema}")
                connection.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
                if connection.exec_driver_sql("SELECT current_schemas(false)").scalar_one() != [schema]:
                    pytest.fail("Test schema is not isolated")
                config = Config("alembic.ini")
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
                yield connection, config
            finally:
                transaction.rollback()
                assert connection.exec_driver_sql(
                    "SELECT to_regnamespace(%s)", (schema,)
                ).scalar_one() is None
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def migrated():
    with isolated_database() as context:
        yield context


@pytest.fixture
def isolated_database_factory():
    return isolated_database


@pytest.fixture
def db(migrated):
    connection, _ = migrated
    with connection.begin_nested() as scope:
        with Session(connection, join_transaction_mode="create_savepoint") as session:
            yield session
        scope.rollback()
