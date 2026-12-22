import hashlib
import sqlite3

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.db.seed import SEED_VERSION
from app.db.session import ensure_database, read_only_engine

TABLES = {
    "suppliers": 8,
    "purchase_orders": 48,
    "purchase_order_lines": None,
    "invoices": 53,
    "invoice_lines": None,
    "deliveries": 48,
}
# Changes only if the generated data changes. If that is intended, bump SEED_VERSION as well.
FINGERPRINT = "f56d2a1a843057e3"


def fingerprint(path) -> str:
    connection = sqlite3.connect(path)
    rows = [connection.execute(f"SELECT * FROM {t} ORDER BY id").fetchall() for t in TABLES]
    connection.close()
    return hashlib.sha256(repr(rows).encode()).hexdigest()[:16]


def test_data_is_reproducible(database, tmp_path):
    second = tmp_path / "second.db"
    ensure_database(second)
    assert fingerprint(second) == fingerprint(database) == FINGERPRINT


def test_row_counts_and_foreign_keys(database):
    connection = sqlite3.connect(database)
    for table, expected in TABLES.items():
        count = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        assert count == expected or (expected is None and count > 0), table
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    connection.close()


def test_startup_keeps_a_current_database_and_rebuilds_a_stale_one(tmp_path):
    path = tmp_path / "ops.db"
    ensure_database(path)
    before = path.stat().st_mtime_ns
    ensure_database(path)
    assert path.stat().st_mtime_ns == before

    connection = sqlite3.connect(path)
    connection.execute("DELETE FROM deliveries")
    connection.execute(f"PRAGMA user_version = {SEED_VERSION + 1}")
    connection.commit()
    connection.close()
    ensure_database(path)
    assert fingerprint(path) == FINGERPRINT
    assert list(tmp_path.iterdir()) == [path]


def test_startup_never_replaces_a_database_it_did_not_create(tmp_path):
    path = tmp_path / "mine.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE precious (x)")
    connection.commit()
    connection.close()
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="left alone"):
        ensure_database(path)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "statement",
    ["DELETE FROM invoices", "UPDATE invoices SET status='paid'", "DROP TABLE suppliers"],
)
def test_application_connection_cannot_write(database, statement):
    engine = read_only_engine(database)
    with engine.connect() as connection, pytest.raises(OperationalError, match="readonly"):
        connection.execute(text(statement))
    engine.dispose()
