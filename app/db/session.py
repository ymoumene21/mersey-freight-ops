"""Opens the database: Postgres when DATABASE_URL is set, otherwise a local SQLite file.

Postgres is set up separately, in app/db/postgres.py. The rest of this file is for SQLite, where
seeding uses a short-lived writable engine and everything that serves requests uses a read-only
one: the file is opened with ``mode=ro``, so a write fails inside SQLite itself no matter what the
application, the agent or a prompt injection asks for.
"""

import os
import sqlite3
from pathlib import Path

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.db.models import Base
from app.db.seed import SEED_VERSION, build_dataset

# Marks a file as ours ("MFOP"), so startup never replaces somebody else's database.
APPLICATION_ID = 0x4D464F50


def open_database(settings: Settings) -> Engine:
    """A read-only engine for whichever database is configured."""
    if settings.database_url:
        # Imported here because the SQLite option must work without a Postgres driver.
        from app.db.postgres import open_read_only

        return open_read_only(settings.database_url.get_secret_value())
    ensure_database(settings.database_path)
    return read_only_engine(settings.database_path)


def read_only_engine(path: Path) -> Engine:
    """Each session opens its own connection, which is cheap for a local file.

    The pool must be explicit. For the URL "sqlite://" SQLAlchemy assumes an in-memory database
    and keeps one connection per thread, closing ones still in use when there are many threads.
    """
    uri = f"{path.resolve().as_uri()}?mode=ro"
    return create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=5),
        poolclass=NullPool,
    )


def _is_current(path: Path) -> bool:
    """True if the file can be used as it is, False if it is missing or safe to replace."""
    if not path.exists():
        return False
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        [application_id] = connection.execute("PRAGMA application_id").fetchone()
        [version] = connection.execute("PRAGMA user_version").fetchone()
        [objects] = connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    finally:
        connection.close()
    if objects and application_id != APPLICATION_ID:
        raise RuntimeError(
            f"{path} was not created by this version of the application, so it has been left "
            "alone. Delete it or set DATABASE_PATH to another file."
        )
    return version == SEED_VERSION


def ensure_database(path: Path) -> None:
    """Create and seed the database unless a current copy already exists.

    The build happens in a temporary file that is moved into place atomically, so a crash or two
    processes starting together can never leave a half-seeded database behind.
    """
    if _is_current(path):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.unlink(missing_ok=True)
    engine = create_engine(f"sqlite:///{temporary}")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session, session.begin():
            session.add_all(build_dataset())
        with engine.begin() as connection:
            connection.execute(text(f"PRAGMA application_id = {APPLICATION_ID:d}"))
            connection.execute(text(f"PRAGMA user_version = {SEED_VERSION:d}"))
        engine.dispose()
        os.replace(temporary, path)
    finally:
        engine.dispose()
        temporary.unlink(missing_ok=True)
