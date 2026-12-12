"""Shared pytest fixtures.

The env var must be set *before* `app` is imported so tests never touch the real
`data/sales.db`.
"""

from __future__ import annotations

import os
import tempfile
from datetime import date, timedelta

import pytest

_TMP_DIR = tempfile.mkdtemp(prefix="tnx-tests-")
os.environ["TNX_DATA_DIR"] = _TMP_DIR

# Imported after the env var, on purpose.
from app import db  # noqa: E402


def _seed_rows() -> list[dict]:
    """Deterministic 2-year, 6-product, 3-region fixture dataset."""
    products = [
        ("Aurora Laptop 14", "Computers", 62000.0, 0.55),
        ("Nimbus Monitor 27", "Computers", 21000.0, 0.50),
        ("Pulse Headphones", "Audio", 8500.0, 0.58),
        ("Echo Speaker Mini", "Audio", 3200.0, 0.52),
        ("Vertex Keyboard", "Accessories", 4100.0, 0.60),
        ("Glide Mouse", "Accessories", 1500.0, 0.62),
    ]
    regions = ["North", "South", "West"]
    channels = ["Online", "Retail", "Partner"]
    segments = ["Consumer", "Business"]

    rows: list[dict] = []
    start = date(2024, 1, 1)
    for i in range(730):
        day = start + timedelta(days=i)
        # seasonal bump in Nov/Dec, small dip in Feb
        month_factor = 1.35 if day.month in (11, 12) else 0.9 if day.month == 2 else 1.0
        for j, (product, category, price, cost_ratio) in enumerate(products):
            if (i + j) % 5:
                continue
            qty = 1 + ((i + j) % 3)
            discount = 0.1 if (i + j) % 4 == 0 else 0.0
            revenue = round(price * qty * (1 - discount), 2)
            rows.append(
                {
                    "order_date": day.isoformat(),
                    "order_id": f"T-{len(rows) + 1:05d}",
                    "customer_id": f"C-{(i * 7 + j) % 120:03d}",
                    "customer_name": f"Customer {(i * 7 + j) % 120:03d}",
                    "product": product,
                    "category": category,
                    "region": regions[(i + j) % 3],
                    "channel": channels[(i + 2 * j) % 3],
                    "segment": segments[(i + j) % 2],
                    "quantity": qty,
                    "unit_price": price,
                    "discount": discount,
                    "revenue": revenue,
                    "cost": round(revenue * cost_ratio, 2),
                    "profit": round(revenue * (1 - cost_ratio), 2),
                }
            )
    return rows


@pytest.fixture(scope="session", autouse=True)
def _clean_db():
    """Start every session from an empty database."""
    from app.config import DB_PATH

    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(str(DB_PATH) + suffix)
        except FileNotFoundError:
            pass
    db.init_db()
    yield
    try:
        os.remove(str(DB_PATH))
    except FileNotFoundError:
        pass


@pytest.fixture(scope="session")
def seed_rows() -> list[dict]:
    return _seed_rows()


@pytest.fixture(scope="session")
def seeded_dataset(seed_rows) -> dict:
    """Insert the fixture rows as dataset `testset1` and return its metadata."""
    from app.config import DB_PATH

    dataset_id = "testset1"
    table = f"ds_{dataset_id}"
    rows = seed_rows
    with db.get_conn() as conn:
        conn.execute(db.dataset_table_ddl(table))
        columns = [c["name"] for c in conn.execute(f'PRAGMA table_info("{table}")')]
        placeholders = ", ".join("?" for _ in columns)
        conn.executemany(
            f'INSERT INTO "{table}" ({", ".join(columns)}) VALUES ({placeholders})',
            [tuple(r[c] for c in columns) for r in rows],
        )
        db.dataset_indexes(conn, table)
        import json

        conn.execute(
            "INSERT OR REPLACE INTO datasets "
            "(id, name, table_name, row_count, date_min, date_max, currency, source, "
            "columns_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                dataset_id,
                "Fixture Dataset",
                table,
                len(rows),
                min(r["order_date"] for r in rows),
                max(r["order_date"] for r in rows),
                "INR",
                "csv",
                json.dumps(sorted(columns)),
                "2026-01-01T00:00:00Z",
            ),
        )
    assert DB_PATH.exists()
    return {
        "id": dataset_id,
        "table": table,
        "row_count": len(rows),
        "rows": rows,
        "date_min": min(r["order_date"] for r in rows),
        "date_max": max(r["order_date"] for r in rows),
    }


@pytest.fixture()
def client():
    """FastAPI test client (imported lazily so backend agents can work solo)."""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
