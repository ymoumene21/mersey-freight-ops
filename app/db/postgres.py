"""Postgres: one-off setup with the owner's login, and the read-only login the app uses.

The web process is never given the owner's login. Setup is a separate command:

    python -m app.db.postgres    # needs DATABASE_OWNER_URL and DATABASE_URL
"""

import sys

from psycopg import sql
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL, Connection, Engine, create_engine, make_url, text
from sqlalchemy.orm import Session

from app.config import ROOT
from app.db.models import Base
from app.db.seed import SEED_VERSION, build_dataset

SCHEMA = "mersey_freight"
# Kept as the schema's comment. It shows the schema is ours, and which data it holds.
MARKER = "mersey-freight-ops seed "
SETUP_LOCK = 0x4D464F50
SETUP_COMMAND = "python -m app.db.postgres"


class SetupSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_ignore_empty=True)

    database_owner_url: SecretStr
    database_url: SecretStr


def _url(value: str) -> URL:
    """Accept the postgres:// form that hosting providers hand out."""
    return make_url(value).set(drivername="postgresql+psycopg")


def _marker(connection: Connection) -> tuple[bool, str]:
    """Whether the schema exists, and its comment."""
    exists, comment = connection.execute(
        text(
            "SELECT to_regnamespace(:s) IS NOT NULL, "
            "obj_description(to_regnamespace(:s)::oid, 'pg_namespace')"
        ),
        {"s": SCHEMA},
    ).one()
    return exists, comment or ""


def _run(connection: Connection, statement: str, **parts: sql.Composable) -> None:
    """Run a statement whose names or literals cannot be bound as parameters."""
    driver = connection.connection.driver_connection
    assert driver is not None  # noqa: S101
    driver.execute(sql.SQL(statement).format(**parts))


def set_up(owner_url: str, app_url: str) -> bool:
    """Create the data and the read-only login. Returns False if the data was already current.

    Everything happens in one transaction, so a failure leaves the database as it was.
    """
    app = _url(app_url)
    if not app.username or not app.password:
        raise RuntimeError("DATABASE_URL needs a user name and a password.")
    if app.username == _url(owner_url).username:
        raise RuntimeError("DATABASE_URL must use a different login from DATABASE_OWNER_URL.")

    schema, role = sql.Identifier(SCHEMA), sql.Identifier(app.username)
    engine = create_engine(_url(owner_url), connect_args={"connect_timeout": 10})
    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SETUP_LOCK})
            exists, comment = _marker(connection)
            if exists and not comment.startswith(MARKER):
                raise RuntimeError(
                    f"The schema {SCHEMA} was not created by this application, so it has been "
                    "left alone. Use another database."
                )
            stale = comment != f"{MARKER}{SEED_VERSION}"
            if stale:
                _run(connection, "DROP SCHEMA IF EXISTS {s} CASCADE", s=schema)
                _run(connection, "CREATE SCHEMA {s}", s=schema)
                _run(connection, "SET LOCAL search_path TO {s}", s=schema)
                Base.metadata.create_all(connection)
                with Session(connection) as session:
                    records = build_dataset()
                    # Parents first, because Postgres enforces the foreign keys as rows arrive.
                    for table in Base.metadata.sorted_tables:
                        session.add_all(r for r in records if r.__table__ is table)
                        session.flush()
                _run(
                    connection,
                    "COMMENT ON SCHEMA {s} IS {marker}",
                    s=schema,
                    marker=sql.Literal(f"{MARKER}{SEED_VERSION}"),
                )
            known = connection.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": app.username}
            ).first()
            if not known:
                _run(
                    connection,
                    "CREATE ROLE {r} LOGIN PASSWORD {p}",
                    r=role,
                    p=sql.Literal(app.password),
                )
            _run(connection, "GRANT USAGE ON SCHEMA {s} TO {r}", s=schema, r=role)
            _run(connection, "GRANT SELECT ON ALL TABLES IN SCHEMA {s} TO {r}", s=schema, r=role)
        return stale
    finally:
        engine.dispose()


def open_read_only(app_url: str) -> Engine:
    """Connect as the application, and refuse to start with a login that could change data."""
    engine = create_engine(
        _url(app_url),
        # One connection for each of the 40 threads that serve requests, so nobody waits for
        # another user's live reply. Most of the time the first five are enough.
        pool_size=5,
        max_overflow=35,
        pool_pre_ping=True,
        connect_args={
            "connect_timeout": 10,
            "options": f"-c search_path={SCHEMA} -c default_transaction_read_only=on",
        },
    )
    try:
        with engine.connect() as connection:
            _, comment = _marker(connection)
            if comment != f"{MARKER}{SEED_VERSION}":
                raise RuntimeError(f"The database is missing or out of date. Run: {SETUP_COMMAND}")
            writable = connection.execute(
                text(
                    "SELECT 1 FROM pg_class WHERE relnamespace = to_regnamespace(:s)::oid "
                    "AND relkind = 'r' "
                    "AND has_table_privilege(oid, 'INSERT, UPDATE, DELETE, TRUNCATE') LIMIT 1"
                ),
                {"s": SCHEMA},
            ).first()
            if writable:
                raise RuntimeError("DATABASE_URL uses a login that can change data. Refusing.")
    except Exception:
        engine.dispose()
        raise
    return engine


if __name__ == "__main__":
    settings = SetupSettings()  # type: ignore[call-arg]  # Read from the environment.
    try:
        created = set_up(
            settings.database_owner_url.get_secret_value(), settings.database_url.get_secret_value()
        )
    except RuntimeError as exc:
        sys.exit(str(exc))
    print("Database created." if created else "Database already up to date.")
