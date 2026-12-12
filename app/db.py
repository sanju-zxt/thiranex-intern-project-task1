"""SQLite storage layer: one file, one metadata table, one table per dataset.

Frozen. Agents import `get_conn`, `init_db`, `DB_PATH`, `data_dir`.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from .config import DATA_DIR, DB_PATH, CANONICAL_COLUMNS, ensure_dirs

# SQLite type for every canonical column.
_COLUMN_TYPES = {
    "order_date": "TEXT NOT NULL",
    "order_id": "TEXT",
    "customer_id": "TEXT",
    "customer_name": "TEXT",
    "product": "TEXT NOT NULL",
    "category": "TEXT",
    "region": "TEXT",
    "channel": "TEXT",
    "segment": "TEXT",
    "quantity": "INTEGER",
    "unit_price": "REAL",
    "discount": "REAL",
    "revenue": "REAL NOT NULL",
    "cost": "REAL",
    "profit": "REAL",
}

_DATASETS_DDL = """
CREATE TABLE IF NOT EXISTS datasets (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    table_name   TEXT NOT NULL,
    row_count    INTEGER NOT NULL,
    date_min     TEXT,
    date_max     TEXT,
    currency     TEXT DEFAULT 'INR',
    source       TEXT,
    columns_json TEXT,
    created_at   TEXT
)
"""


def data_dir():
    """Return the data directory, creating it if needed."""
    ensure_dirs()
    return DATA_DIR


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with row dictionaries and safe pragmas."""
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def dataset_table_ddl(table_name: str) -> str:
    """Build the CREATE TABLE statement for a dataset table."""
    if not table_name.startswith("ds_") or not table_name.replace("_", "").isalnum():
        raise ValueError(f"unsafe table name: {table_name!r}")
    cols = ", ".join(f'"{c}" {_COLUMN_TYPES[c]}' for c in CANONICAL_COLUMNS)
    return f'CREATE TABLE IF NOT EXISTS "{table_name}" ({cols})'


def init_db() -> None:
    """Create the metadata table and any missing dataset tables."""
    with get_conn() as conn:
        conn.execute(_DATASETS_DDL)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_datasets_created ON datasets(created_at)")
        for row in conn.execute("SELECT table_name FROM datasets").fetchall():
            conn.execute(dataset_table_ddl(row["table_name"]))


def dataset_indexes(conn: sqlite3.Connection, table_name: str) -> None:
    """Create the indexes every dashboard query relies on."""
    safe = table_name
    if not safe.startswith("ds_") or not safe.replace("_", "").isalnum():
        raise ValueError(f"unsafe table name: {table_name!r}")
    conn.execute(f'CREATE INDEX IF NOT EXISTS "ix_{safe}_date" ON "{safe}"(order_date)')
    conn.execute(f'CREATE INDEX IF NOT EXISTS "ix_{safe}_product" ON "{safe}"(product)')
