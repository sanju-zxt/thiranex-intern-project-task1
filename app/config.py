"""Project paths and constants. Frozen: imported by every backend module."""

from __future__ import annotations

import os
from pathlib import Path

APP_VERSION = "1.0.0"

ROOT_DIR = Path(__file__).resolve().parent.parent
# Overridable so the test-suite never touches the real data directory.
DATA_DIR = Path(os.environ.get("TNX_DATA_DIR", str(ROOT_DIR / "data")))
SAMPLE_DIR = DATA_DIR / "sample"
WEB_DIR = ROOT_DIR / "web"
DB_PATH = DATA_DIR / "sales.db"

SAMPLE_CSV = SAMPLE_DIR / "sales_2024_2025.csv"
SAMPLE_XLSX = SAMPLE_DIR / "sales_2024_2025.xlsx"

DEFAULT_CURRENCY = "INR"
MAX_UPLOAD_BYTES = 60 * 1024 * 1024  # 60 MB
PREVIEW_ROWS = 25
TABLE_ROWS = 200
PRODUCT_FILTER_LIMIT = 200

CANONICAL_COLUMNS = [
    "order_date",
    "order_id",
    "customer_id",
    "customer_name",
    "product",
    "category",
    "region",
    "channel",
    "segment",
    "quantity",
    "unit_price",
    "discount",
    "revenue",
    "cost",
    "profit",
]

TABLE_COLUMNS = [
    "order_date",
    "order_id",
    "product",
    "category",
    "region",
    "channel",
    "quantity",
    "revenue",
    "profit",
]

GRANULARITIES = ("day", "week", "month", "quarter", "year")

CHART_PALETTE = [
    "#4F8CFF",
    "#22D3EE",
    "#34D399",
    "#FBBF24",
    "#A78BFA",
    "#F87171",
    "#60A5FA",
    "#F472B6",
]


def ensure_dirs() -> None:
    """Create the runtime directories if they do not exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    WEB_DIR.mkdir(parents=True, exist_ok=True)
