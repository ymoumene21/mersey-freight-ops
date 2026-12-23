"""Postgres setup and permissions. Skipped unless TEST_POSTGRES_OWNER_URL is set, as it is in CI."""

import uuid

import pytest
from sqlalchemy import create_engine, make_url, select, text
from sqlalchemy.exc import ProgrammingError

from app.db.models import Base
from app.db.session import read_only_engine
from tests.conftest import POSTGRES_OWNER_URL, app_url

if not POSTGRES_OWNER_URL:
    pytest.skip("needs TEST_POSTGRES_OWNER_URL", allow_module_level=True)

from app.db.postgres import SCHEMA, open_read_only, set_up


def as_owner(url: str, *statements: str) -> None:
    engine = create_engine(
        make_url(url).set(drivername="postgresql+psycopg"), isolation_level="AUTOCOMMIT"
    )
    with engine.connect() as connection:
        for statement in statements:
            connection.execute(text(statement))
    engine.dispose()


def rows(engine) -> dict:
    with engine.connect() as connection:
        return {
            t.name: [tuple(r) for r in connection.execute(select(t).order_by(t.c.id))]
            for t in Base.metadata.sorted_tables
        }


@pytest.fixture
def empty():
    """The owner's URL for a new, empty database."""
    name = f"test_{uuid.uuid4().hex}"
    as_owner(POSTGRES_OWNER_URL, f"CREATE DATABASE {name}")
    yield make_url(POSTGRES_OWNER_URL).set(database=name).render_as_string(hide_password=False)
    as_owner(POSTGRES_OWNER_URL, f"DROP DATABASE {name} WITH (FORCE)")


def test_holds_the_same_data_as_sqlite(empty, database):
    assert set_up(empty, app_url(empty)) is True
    postgres, sqlite = open_read_only(app_url(empty)), read_only_engine(database)
    assert rows(postgres) == rows(sqlite)
    postgres.dispose()
    sqlite.dispose()


def test_setup_keeps_current_data_and_rebuilds_stale_data(empty):
    set_up(empty, app_url(empty))
    as_owner(empty, f"DELETE FROM {SCHEMA}.deliveries")
    assert set_up(empty, app_url(empty)) is False
    engine = open_read_only(app_url(empty))
    assert rows(engine)["deliveries"] == []
    engine.dispose()

    as_owner(empty, f"COMMENT ON SCHEMA {SCHEMA} IS 'mersey-freight-ops seed 0'")
    with pytest.raises(RuntimeError, match="out of date"):
        open_read_only(app_url(empty))
    assert set_up(empty, app_url(empty)) is True
    engine = open_read_only(app_url(empty))
    assert len(rows(engine)["deliveries"]) == 48
    engine.dispose()


def test_setup_never_replaces_a_schema_it_did_not_create(empty):
    as_owner(empty, f"CREATE SCHEMA {SCHEMA}", f"CREATE TABLE {SCHEMA}.precious (x int)")
    with pytest.raises(RuntimeError, match="left alone"):
        set_up(empty, app_url(empty))
    as_owner(empty, f"SELECT x FROM {SCHEMA}.precious")


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM invoices",
        "UPDATE invoices SET status = 'paid'",
        "DROP TABLE suppliers",
        f"CREATE TABLE {SCHEMA}.extra (x int)",
    ],
)
def test_application_login_cannot_write(empty, statement):
    """The permissions hold even if something switches the session out of read-only mode."""
    set_up(empty, app_url(empty))
    engine = open_read_only(app_url(empty))
    with engine.connect() as connection:
        with pytest.raises(Exception, match="read-only transaction"):
            connection.execute(text(statement))
        connection.rollback()
        connection.execute(text("SET TRANSACTION READ WRITE"))
        with pytest.raises(ProgrammingError, match=r"permission denied|must be owner"):
            connection.execute(text(statement))
    engine.dispose()


def test_refuses_a_login_that_can_write(empty):
    set_up(empty, app_url(empty))
    with pytest.raises(RuntimeError, match="can change data"):
        open_read_only(empty)
    with pytest.raises(RuntimeError, match="different login"):
        set_up(empty, empty)


def test_refuses_a_database_that_was_never_set_up(empty):
    with pytest.raises(RuntimeError, match=r"app\.db\.postgres"):
        open_read_only(empty)
