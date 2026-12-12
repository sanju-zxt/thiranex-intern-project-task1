"""Import sales data (CSV / Excel / external databases) into canonical datasets.

Every dataset is normalised to the schema in ``app/config.py`` and stored in its
own SQLite table (``ds_<id>``) plus one row in the ``datasets`` metadata table.
All public functions raise :class:`IngestError` with an actionable message when
the input cannot be used; the API layer only has to translate that to HTTP 400.

Row-level problems are dropped, not fatal (an unreadable date, a blank product,
a non-finite or negative revenue). The drop counts are reported through the
``app.ingest`` logger so the ingest report never disappears silently.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
import sqlite3
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote, urlsplit

import numpy as np
import pandas as pd

from . import db
from .config import (
    CANONICAL_COLUMNS,
    DEFAULT_CURRENCY,
    PREVIEW_ROWS,
    PRODUCT_FILTER_LIMIT,
    ROOT_DIR,
    SAMPLE_CSV,
    TABLE_COLUMNS,
)
from .models import DatasetMeta, FilterOptions, ImportRequest, Preview

logger = logging.getLogger("app.ingest")

# How many rows one ``executemany`` call carries; keeps memory flat on big files.
CHUNK_ROWS = 1000
# Hard ceiling for reading an external database, so a stray ``SELECT *`` on a
# 50M-row production table cannot exhaust memory.
MAX_IMPORT_ROWS = 2_000_000
# Excel stores dates as days since 1899-12-30.
_EXCEL_EPOCH = "1899-12-30"

_DEFAULTS = {
    "category": "Uncategorised",
    "region": "Unspecified",
    "channel": "Unspecified",
    "segment": "Unspecified",
}

_DEFAULT_COST_RATIO = 0.6

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_DATASET_ID_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_NUMERIC_TEXT_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")
_CURRENCY_CHARS = "$₹€£¥₩¢"


class IngestError(Exception):
    """Raised when a file or database cannot be turned into a dataset."""


# ---------------------------------------------------------------------------
# Column aliases
# ---------------------------------------------------------------------------
#
# Keys are *normalised* header names: lowercase, every run of non-alphanumeric
# characters removed. That makes "Order Date", "order_date", "OrderDate" and
# "ORDER-DATE" the same key. Aliases are split in two tiers: a strong alias
# always wins, a weak one ("name", "id", "value") is only used as a fallback so
# a generic column cannot hijack a specific match.

_CANONICAL_KEYS: dict[str, str] = {}


def _normalise_header(name: Any) -> str:
    """Fold a header to lowercase alphanumerics ("Order Date" -> "orderdate")."""
    return re.sub(r"[^a-z0-9]+", "", str(name).strip().lower())


_CANONICAL_KEYS.update(
    {_normalise_header(column): column for column in CANONICAL_COLUMNS}
)

_STRONG_ALIASES: dict[str, str] = {}


def _alias(canonical: str, *aliases: str) -> None:
    for alias in aliases:
        _STRONG_ALIASES[alias] = canonical


_alias(
    "order_date",
    "date",
    "orderdate",
    "orderdt",
    "dateoforder",
    "orderplaced",
    "orderplaceddate",
    "ordercreated",
    "transactiondate",
    "invoicedate",
    "saledate",
    "purchasedate",
    "billingdate",
    "bookingdate",
    "dt",
)
_alias(
    "product",
    "item",
    "itemname",
    "productname",
    "producttitle",
    "productdescription",
    "description",
    "sku",
    "skucode",
    "productcode",
    "itemcode",
    "goods",
    "merchandise",
    "model",
    "article",
)
_alias(
    "revenue",
    "sales",
    "amount",
    "total",
    "gmv",
    "netsales",
    "grosssales",
    "totalrevenue",
    "totalamount",
    "totalvalue",
    "orderamount",
    "ordertotal",
    "ordervalue",
    "saleamount",
    "salestotal",
    "salesvalue",
    "grandtotal",
    "turnover",
    "lineamount",
    "linetotal",
    "netamount",
    "grossamount",
    "revenueamount",
)
_alias(
    "quantity",
    "qty",
    "units",
    "unitssold",
    "qtysold",
    "quantitysold",
    "noofunits",
    "numberofunits",
    "numunits",
    "pieces",
    "pcs",
    "nos",
)
_alias(
    "unit_price",
    "price",
    "unitprice",
    "priceperunit",
    "unitrate",
    "sellingprice",
    "saleprice",
    "listprice",
    "itemprice",
    "productprice",
    "priceeach",
    "rate",
    "mrp",
)
_alias(
    "discount",
    "disc",
    "discountpct",
    "discountpercent",
    "discountrate",
    "discountpercentage",
    "percentoff",
    "pctoff",
    "off",
)
_alias(
    "cost",
    "cogs",
    "costofgoods",
    "costofgoodssold",
    "totalcost",
    "productcost",
    "costprice",
    "costamount",
    "purchasecost",
    "expense",
    "expenses",
)
_alias(
    "profit",
    "netprofit",
    "grossprofit",
    "profitamount",
    "profitvalue",
    "marginamount",
    "earnings",
    "netincome",
)
_alias(
    "order_id",
    "orderid",
    "orderno",
    "ordernumber",
    "ordernum",
    "invoice",
    "invoiceno",
    "invoicenumber",
    "invoiceid",
    "transactionid",
    "txnid",
    "transactionno",
    "saleid",
    "receipt",
    "receiptid",
    "receiptno",
    "orderref",
    "orderreference",
    "reference",
    "ref",
    "billno",
    "billid",
    "billnumber",
)
_alias(
    "customer_id",
    "customerid",
    "custid",
    "customernumber",
    "custno",
    "custcode",
    "clientid",
    "buyerid",
    "userid",
    "accountid",
    "memberid",
)
_alias(
    "customer_name",
    "customer",
    "customername",
    "client",
    "clientname",
    "buyer",
    "buyername",
    "contact",
    "contactname",
    "customerdetails",
    "customerfullname",
    "nameofcustomer",
    "purchaser",
)
_alias(
    "category",
    "productcategory",
    "cat",
    "department",
    "dept",
    "producttype",
    "categoryname",
    "productgroup",
    "group",
    "class",
    "subcategory",
)
_alias(
    "region",
    "state",
    "country",
    "zone",
    "territory",
    "area",
    "city",
    "location",
    "salesregion",
    "geography",
    "regionname",
)
_alias(
    "channel",
    "saleschannel",
    "source",
    "medium",
    "platform",
    "marketplace",
    "channeltype",
    "store",
    "storetype",
    "shop",
    "outlet",
)
_alias(
    "segment",
    "customersegment",
    "customertype",
    "segmentname",
    "segmenttype",
    "buyertype",
    "audience",
    "tier",
    "customerclass",
)

# alias -> (canonical column, priority). Lower priority number wins.
_WEAK_ALIASES: dict[str, tuple[str, int]] = {
    "name": ("customer_name", 2),
    "id": ("order_id", 2),
    "value": ("revenue", 2),
    "count": ("quantity", 2),
    "type": ("category", 2),
}

# Trailing currency words tolerated on a header, e.g. "Revenue (INR)".
_CURRENCY_SUFFIXES = ("inr", "usd", "eur", "gbp", "aed", "rupees", "dollars", "euros")


def _lookup_alias(normalised: str) -> tuple[str | None, int]:
    """Return ``(canonical_column, priority)`` for a normalised header."""
    if normalised in _CANONICAL_KEYS:
        return _CANONICAL_KEYS[normalised], 0
    if normalised in _STRONG_ALIASES:
        return _STRONG_ALIASES[normalised], 1
    if normalised in _WEAK_ALIASES:
        return _WEAK_ALIASES[normalised]
    # "Revenue (INR)" -> "revenueinr": strip a trailing currency word and retry.
    for suffix in _CURRENCY_SUFFIXES:
        if normalised.endswith(suffix) and len(normalised) > len(suffix) + 2:
            base = normalised[: -len(suffix)]
            if base in _CANONICAL_KEYS:
                return _CANONICAL_KEYS[base], 3
            if base in _STRONG_ALIASES:
                return _STRONG_ALIASES[base], 4
            break
    return None, 99


def _resolve_columns(columns: Iterable[Any]) -> tuple[dict[str, tuple[int, int, Any]], list[Any]]:
    """Map source columns onto canonical columns.

    Returns ``{canonical: (priority, position, source_column)}`` plus the list of
    source columns that were not used (reported as a warning).
    """
    assigned: dict[str, tuple[int, int, Any]] = {}
    names = list(columns)
    for position, column in enumerate(names):
        canonical, priority = _lookup_alias(_normalise_header(column))
        if canonical is None:
            continue
        current = assigned.get(canonical)
        if current is None or priority < current[0]:
            assigned[canonical] = (priority, position, column)
    used = {position for _, position, _ in assigned.values()}
    dropped = [column for position, column in enumerate(names) if position not in used]
    return assigned, dropped


# ---------------------------------------------------------------------------
# Value coercion
# ---------------------------------------------------------------------------


def _clean_text(value: Any) -> str | None:
    """Return a trimmed string, or ``None`` for blanks/NaN."""
    if value is None:
        return None
    if isinstance(value, (float, int, np.integer, np.floating)) and not isinstance(value, bool):
        number = float(value)
        if math.isnan(number):
            return None
        if math.isfinite(number) and number.is_integer() and isinstance(
            value, (float, np.floating)
        ):
            return str(int(number))
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        return text or None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):  # pragma: no cover - exotic cell types
        pass
    text = str(value).strip()
    return text or None


def _clean_texts(values: pd.Series) -> pd.Series:
    return values.map(_clean_text)


def _clean_number_text(value: Any) -> Any:
    """Turn ``"₹1,234.50"`` / ``"(12.5)"`` / ``"1.234,56"`` into a parseable string."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return None
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    for char in _CURRENCY_CHARS:
        text = text.replace(char, "")
    text = text.replace("%", "").replace("\u00a0", "").replace(" ", "")
    text = text.replace("'", "")
    text = text.replace("INR", "").replace("inr", "").replace("USD", "").replace("usd", "")
    if not text:
        return None
    if "," in text and "." in text:
        # Whichever separator comes last is the decimal separator.
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        head, _, tail = text.rpartition(",")
        # "1,234" is thousands; "1234,56" is a European decimal comma.
        if len(tail) == 3 and head:
            text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
    if negative:
        text = "-" + text
    return text


def _to_number(values: pd.Series | None) -> pd.Series | None:
    """Coerce a column to float64, NaN where the value is unparseable."""
    if values is None:
        return None
    if pd.api.types.is_numeric_dtype(values):
        return (
            pd.to_numeric(values, errors="coerce")
            .astype("float64")
            .replace([np.inf, -np.inf], np.nan)
        )
    cleaned = values.map(_clean_number_text)
    return (
        pd.to_numeric(cleaned, errors="coerce")
        .astype("float64")
        .replace([np.inf, -np.inf], np.nan)
    )


def _parse_dates(values: pd.Series) -> pd.Series:
    """Parse a date column: Excel serials, yyyymmdd ints, then text dates.

    Text is first read with month-first inference (ISO and friends) and any row
    that fails is retried with ``dayfirst=True`` so ``2024-31-12`` still lands.
    """
    raw = values.reset_index(drop=True)
    result = pd.Series(pd.NaT, index=raw.index, dtype="datetime64[ns]")

    numeric = pd.Series(False, index=raw.index)
    for position, value in enumerate(raw):
        if isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(value, bool):
            numeric.iloc[position] = True
        elif isinstance(value, str) and _NUMERIC_TEXT_RE.match(value.strip()):
            numeric.iloc[position] = True

    if numeric.any():
        numbers = pd.to_numeric(raw[numeric].map(_clean_number_text), errors="coerce")
        parsed = pd.Series(pd.NaT, index=numbers.index, dtype="datetime64[ns]")
        for position, number in numbers.items():
            if not math.isfinite(number):
                continue
            if 19000101 <= number <= 29991231 and float(number).is_integer():
                # yyyymmdd written as an integer, e.g. 20240105.
                parsed.loc[position] = pd.to_datetime(
                    str(int(number)), format="%Y%m%d", errors="coerce"
                )
            elif 10000 <= number <= 2958465:
                # Plausible Excel serial (1927-01-01 .. 9999-12-31); four digit
                # numbers are treated as years/labels, not serials.
                parsed.loc[position] = pd.to_datetime(
                    number, unit="D", origin=_EXCEL_EPOCH, errors="coerce"
                )
        result.loc[parsed.index] = parsed.to_numpy()

    text_mask = ~numeric
    if text_mask.any():
        text = raw[text_mask].map(_clean_text)
        present = text.notna()
        if present.any():
            first = pd.to_datetime(
                text[present], errors="coerce", format="mixed", dayfirst=False
            )
            result.loc[text[present].index] = first.to_numpy()
            retry = text[present].index[first.isna()]
            if len(retry):
                second = pd.to_datetime(
                    text.loc[retry], errors="coerce", format="mixed", dayfirst=True
                )
                result.loc[retry] = second.to_numpy()
    return result


def _parse_discounts(values: pd.Series | None, row_count: int) -> pd.Series:
    """Normalise discounts to a 0..1 fraction, understanding ``"10%"`` and ``10``."""
    if values is None:
        return pd.Series(0.0, index=range(row_count), dtype="float64")
    numbers = _to_number(values)
    assert numbers is not None
    percents = values.map(
        lambda v: isinstance(v, str) and "%" in v or isinstance(v, str) and "pct" in v.lower()
    )
    numbers = numbers.mask(percents, numbers / 100.0)
    # Values above 1 are percentages ("15" -> 0.15); below zero is meaningless.
    numbers = numbers.mask(numbers > 1.0, numbers / 100.0)
    numbers = numbers.where(numbers >= 0, 0.0)
    numbers = numbers.where(numbers <= 1.0, 1.0)
    return numbers.fillna(0.0).astype("float64")


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------


def _empty_frame(count: int) -> pd.DataFrame:
    return pd.DataFrame(index=range(count))


def normalise_frame(frame: pd.DataFrame, label: str) -> pd.DataFrame:
    """Return ``frame`` mapped onto the canonical schema (unusable rows dropped).

    Raises :class:`IngestError` when a required field is missing or no row can
    be salvaged.
    """
    if frame is None or len(frame) == 0:
        raise IngestError(
            f"{label} contains no data rows. Add a header row plus at least one "
            "sale, then upload again."
        )

    frame = frame.reset_index(drop=True)
    frame.columns = [str(column).strip() for column in frame.columns]
    # Column labels must be unique for the alias resolver to report positions.
    frame = frame.loc[:, ~frame.columns.str.startswith("Unnamed:")]
    if frame.shape[1] == 0:
        raise IngestError(
            f"{label} has no usable columns. The first row must be a header row "
            "such as 'Order Date, Product, Quantity, Unit Price'."
        )

    assigned, dropped = _resolve_columns(frame.columns)
    unknown = [str(column) for column in dropped]
    if unknown:
        logger.warning(
            "%s: dropped %d unrecognised column(s): %s",
            label,
            len(unknown),
            ", ".join(unknown[:12]) + (" ..." if len(unknown) > 12 else ""),
        )

    order_date_column = assigned.get("order_date")
    product_column = assigned.get("product")
    if order_date_column is None:
        raise IngestError(
            f"{label} is missing a date column. Rename a column to 'Order Date' "
            "(or 'date') and upload again. Found columns: "
            f"{', '.join(str(c) for c in frame.columns[:15])}."
        )
    if product_column is None:
        raise IngestError(
            f"{label} is missing a product column. Rename a column to 'Product' "
            "(or 'Item' / 'SKU') and upload again. Found columns: "
            f"{', '.join(str(c) for c in frame.columns[:15])}."
        )
    if "revenue" not in assigned and not (
        "unit_price" in assigned and "quantity" in assigned
    ):
        raise IngestError(
            f"{label} is missing a revenue column. Provide 'Revenue' / 'Sales' / "
            "'Amount' (or both 'Quantity' and 'Unit Price' so revenue can be "
            "derived)."
        )

    def column(canonical: str) -> pd.Series | None:
        found = assigned.get(canonical)
        if found is None:
            return None
        return frame.iloc[:, found[1]]

    row_count = len(frame)
    dates = _parse_dates(column("order_date"))
    products = _clean_texts(column("product"))

    quantity_raw = _to_number(column("quantity"))
    if quantity_raw is None:
        quantity = pd.Series(1, index=frame.index, dtype="int64")
    else:
        quantity = (
            quantity_raw.fillna(1).round().clip(lower=0, upper=1_000_000).astype("int64")
        )

    discount = _parse_discounts(column("discount"), row_count)

    unit_price_raw = _to_number(column("unit_price"))
    revenue_raw = _to_number(column("revenue"))

    if revenue_raw is not None:
        revenue = revenue_raw
    else:
        assert unit_price_raw is not None
        revenue = quantity * unit_price_raw * (1.0 - discount)

    if unit_price_raw is not None:
        unit_price = unit_price_raw
    else:
        with_price = quantity.where(quantity > 0)
        unit_price = revenue / with_price

    revenue = revenue.astype("float64")
    unit_price = unit_price.astype("float64").fillna(0.0)

    cost_raw = _to_number(column("cost"))
    cost = (revenue * _DEFAULT_COST_RATIO) if cost_raw is None else cost_raw.fillna(
        revenue * _DEFAULT_COST_RATIO
    )
    profit_raw = _to_number(column("profit"))
    revenue_rounded = revenue.round(2)
    cost_rounded = cost.astype("float64").round(2)
    if profit_raw is None:
        profit = (revenue_rounded - cost_rounded).round(2)
    else:
        profit = profit_raw.fillna(revenue_rounded - cost_rounded).round(2)

    bad_date = dates.isna()
    bad_product = products.isna()
    bad_revenue = ~np.isfinite(revenue) | (revenue < 0)
    keep = ~(bad_date | bad_product | bad_revenue)
    kept = int(keep.sum())
    dropped_rows = row_count - kept
    if dropped_rows:
        logger.warning(
            "%s: dropped %d of %d rows (%d unreadable date, %d missing product, "
            "%d non-finite/negative revenue); %d rows imported.",
            label,
            dropped_rows,
            row_count,
            int(bad_date.sum()),
            int(bad_product.sum()),
            int(bad_revenue.sum()),
            kept,
        )
    if kept == 0:
        raise IngestError(
            f"No usable rows in {label}: all {row_count} rows were rejected "
            f"({int(bad_date.sum())} unreadable dates, {int(bad_product.sum())} "
            f"missing product names, {int(bad_revenue.sum())} invalid revenues). "
            "Check the date format and that revenue is a positive number."
        )

    order_ids = _clean_texts(column("order_id")) if column("order_id") is not None else None
    customer_ids = (
        _clean_texts(column("customer_id")) if column("customer_id") is not None else None
    )
    customer_names = (
        _clean_texts(column("customer_name")) if column("customer_name") is not None else None
    )

    def text_column(canonical: str, default: str | None = None) -> pd.Series:
        values = _clean_texts(column(canonical)) if column(canonical) is not None else None
        if values is None:
            if default is None:
                return pd.Series([None] * row_count, index=frame.index, dtype="object")
            return pd.Series(default, index=frame.index, dtype="object")
        if default is None:
            return values
        return values.fillna(default)

    result = pd.DataFrame(index=frame.index)
    result["order_date"] = dates.dt.strftime("%Y-%m-%d")
    if order_ids is None:
        result["order_id"] = [
            f"ROW-{number:04d}" for number in range(1, row_count + 1)
        ]
    else:
        result["order_id"] = order_ids
    result["customer_id"] = customer_ids if customer_ids is not None else None
    result["customer_name"] = customer_names if customer_names is not None else None
    result["product"] = products
    result["category"] = text_column("category", _DEFAULTS["category"])
    result["region"] = text_column("region", _DEFAULTS["region"])
    result["channel"] = text_column("channel", _DEFAULTS["channel"])
    result["segment"] = text_column("segment", _DEFAULTS["segment"])
    result["quantity"] = quantity
    result["unit_price"] = unit_price.round(2)
    result["discount"] = discount.round(4)
    result["revenue"] = revenue_rounded
    result["cost"] = cost_rounded
    result["profit"] = profit

    result = result.loc[keep.to_numpy()].reset_index(drop=True)
    # Any order_id missing in a partially filled column still gets a stable id.
    missing_ids = result["order_id"].isna()
    if missing_ids.any():
        result.loc[missing_ids, "order_id"] = [
            f"ROW-{number:04d}"
            for number in (result.index[missing_ids].to_numpy() + 1)
        ]
    result = result[list(CANONICAL_COLUMNS)]
    return result


# ---------------------------------------------------------------------------
# Reading inputs
# ---------------------------------------------------------------------------

_TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252")


def _decode(data: bytes, label: str) -> str:
    """Decode an uploaded text file, tolerating a BOM or a cp1252 export."""
    if not data:
        raise IngestError(f"{label} is empty. Choose a CSV or Excel file with data.")
    for encoding in _TEXT_ENCODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise IngestError(
        f"Could not decode {label}. Save it as UTF-8 CSV (Excel: File > Save As > "
        "CSV UTF-8) and upload again."
    )


def _sniff_delimiter(text: str) -> str:
    """Guess the CSV delimiter, falling back to a comma."""
    sample = text[:8192]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        # Sniffer also fails on a single-column file; a comma is still safest.
        return ","


def _read_csv(data: bytes, label: str) -> pd.DataFrame:
    text = _decode(data, label)
    delimiter = _sniff_delimiter(text)
    options = dict(
        sep=delimiter,
        dtype=str,
        skip_blank_lines=True,
        skipinitialspace=True,
    )
    try:
        frame = pd.read_csv(io.StringIO(text), **options)
    except pd.errors.EmptyDataError as exc:
        raise IngestError(
            f"{label} has no readable rows. The first line must be a header row."
        ) from exc
    except pd.errors.ParserError:
        # Real-world exports often carry a stray trailing comma. Keep the good
        # rows and say so instead of refusing the whole file.
        try:
            frame = pd.read_csv(io.StringIO(text), on_bad_lines="skip", **options)
        except (pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
            raise IngestError(
                f"Could not parse {label} as CSV: {exc}. Check that every row has "
                "the same number of fields as the header, or re-export it."
            ) from exc
        logger.warning("%s: skipped rows with the wrong number of fields.", label)
    return frame.dropna(axis=1, how="all")


def _read_excel(data: bytes, label: str, sheet: str | None) -> pd.DataFrame:
    try:
        book = pd.ExcelFile(io.BytesIO(data), engine="openpyxl")
    except Exception as exc:  # openpyxl raises a zoo of exception types
        raise IngestError(
            f"Could not open {label} as an Excel workbook ({type(exc).__name__}). "
            "Upload a .xlsx file, or re-save a legacy .xls workbook as .xlsx / CSV."
        ) from exc

    sheet_name: Any = 0
    if sheet not in (None, ""):
        available = [str(name) for name in book.sheet_names]
        if sheet not in available:
            raise IngestError(
                f"Sheet {sheet!r} does not exist in {label}. Available sheets: "
                f"{', '.join(available) or 'none'}."
            )
        sheet_name = sheet
    try:
        return pd.read_excel(book, sheet_name=sheet_name, dtype=object)
    except Exception as exc:
        raise IngestError(
            f"Could not read sheet {sheet_name!r} from {label}: {type(exc).__name__}."
        ) from exc


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


_db_ready = False


def _ensure_db() -> None:
    """Create the metadata table once per process (or after a wiped data dir)."""
    global _db_ready
    if not _db_ready or not Path(db.DB_PATH).exists():
        db.init_db()
        _db_ready = True


def _python_value(value: Any) -> Any:
    """Convert a pandas/numpy scalar into something sqlite3 can bind."""
    if value is None:
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if math.isnan(float(value)) else float(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, float) and math.isnan(value):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):  # pragma: no cover - exotic cell types
        pass
    return value


def _bindable(frame: pd.DataFrame) -> pd.DataFrame:
    """Cast every cell to a native Python type (boxed object columns)."""
    return frame.astype(object).where(pd.notna(frame), None).astype(object)


def _allocate(conn: sqlite3.Connection) -> tuple[str, str]:
    """Return an unused ``(dataset_id, table_name)`` pair."""
    while True:
        dataset_id = uuid.uuid4().hex[:8]
        table = f"ds_{dataset_id}"
        taken = conn.execute("SELECT 1 FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if taken is None and exists is None:
            return dataset_id, table


def _store(
    frame: pd.DataFrame,
    *,
    name: str,
    currency: str,
    source: str,
) -> DatasetMeta:
    """Write ``frame`` into a fresh ``ds_<id>`` table plus its metadata row."""
    _ensure_db()
    if frame.empty:
        raise IngestError("Nothing to import: the dataset would contain zero rows.")

    dataset_name = (name or "").strip() or "Untitled dataset"
    currency_code = (currency or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    columns = list(CANONICAL_COLUMNS)

    dates = frame["order_date"].astype(str)
    date_min = str(dates.min())
    date_max = str(dates.max())
    row_count = int(len(frame))

    insert_columns = ", ".join(f'"{column}"' for column in columns)
    placeholders = ", ".join("?" for _ in columns)
    payload = _bindable(frame)

    with db.get_conn() as conn:
        dataset_id, table = _allocate(conn)
        conn.execute(db.dataset_table_ddl(table))
        insert_sql = f'INSERT INTO "{table}" ({insert_columns}) VALUES ({placeholders})'
        for start in range(0, row_count, CHUNK_ROWS):
            chunk = payload.iloc[start : start + CHUNK_ROWS]
            conn.executemany(
                insert_sql,
                [tuple(_python_value(v) for v in record) for record in chunk.itertuples(index=False, name=None)],
            )
        db.dataset_indexes(conn, table)
        conn.execute(
            "INSERT INTO datasets "
            "(id, name, table_name, row_count, date_min, date_max, currency, source, "
            "columns_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                dataset_id,
                dataset_name,
                table,
                row_count,
                date_min,
                date_max,
                currency_code,
                source,
                json.dumps(sorted(columns)),
                created_at,
            ),
        )

    logger.info(
        "Imported dataset %s (%s): %d rows, %s..%s from %s",
        dataset_id,
        dataset_name,
        row_count,
        date_min,
        date_max,
        source,
    )
    return DatasetMeta(
        id=dataset_id,
        name=dataset_name,
        row_count=row_count,
        date_min=date_min,
        date_max=date_max,
        currency=currency_code,
        source=source,
        columns=sorted(columns),
        created_at=created_at,
    )


def _ingest_frame(
    frame: pd.DataFrame,
    *,
    filename: str,
    name: str | None,
    currency: str,
    source: str,
    label: str,
) -> DatasetMeta:
    """Normalise then store one in-memory frame."""
    normalised = normalise_frame(frame, label)
    display_name = (name or "").strip()
    if not display_name:
        display_name = Path(filename).stem.replace("_", " ").strip() or "Imported dataset"
    return _store(normalised, name=display_name, currency=currency, source=source)


# ---------------------------------------------------------------------------
# Public ingest API
# ---------------------------------------------------------------------------


def ingest_file(
    data: bytes,
    filename: str,
    name: str | None = None,
    currency: str = DEFAULT_CURRENCY,
    sheet: str | None = None,
) -> DatasetMeta:
    """Import an uploaded CSV/Excel file and return the stored dataset metadata."""
    if data is None:
        raise IngestError("No file content received. Choose a CSV or Excel file.")
    filename = (filename or "upload").strip()
    suffix = Path(filename).suffix.lower()
    label = filename or "the uploaded file"

    if suffix in (".xlsx", ".xls", ".xlsm"):
        frame = _read_excel(data, label, sheet)
        source = "excel"
    elif suffix in (".csv", ".txt", ".tsv", ""):
        frame = _read_csv(data, label)
        source = "csv"
    else:
        raise IngestError(
            f"Unsupported file type {suffix or '(none)'!r} for {label}. Upload a "
            ".csv, .xlsx or .xls file."
        )

    return _ingest_frame(
        frame,
        filename=filename,
        name=name,
        currency=currency,
        source=source,
        label=label,
    )


def _validate_identifier(value: str, field: str) -> str:
    """Validate a SQL table name (optionally schema-qualified)."""
    text = (value or "").strip()
    parts = text.split(".")
    if not text or not all(_IDENT_RE.match(part) for part in parts):
        raise IngestError(
            f"Invalid {field} name {value!r}. Use letters, digits and underscores, "
            "optionally schema-qualified (e.g. public.sales)."
        )
    return text


def _validate_query(value: str) -> str:
    """Accept one read-only ``SELECT``/``WITH`` statement."""
    text = (value or "").strip()
    if not text:
        raise IngestError("The SQL query is empty.")
    body = text[:-1].rstrip() if text.endswith(";") else text
    if ";" in body:
        raise IngestError("Only a single SELECT statement can be imported.")
    if not re.match(r"^(select|with)\b", body, re.IGNORECASE):
        raise IngestError("Only SELECT / WITH queries can be imported (read-only).")
    return body


def _quoted(table: str, quote: str = '"') -> str:
    """Quote each part of a validated, possibly schema-qualified table name."""
    return ".".join(f"{quote}{part}{quote}" for part in table.split("."))


def _parse_url(connection: str, scheme: str) -> tuple[str, int, str, str, str]:
    """Split a database URL into ``(host, port, user, password, database)``."""
    text = (connection or "").strip()
    if scheme == "postgres" and text.startswith("postgres://"):
        text = "postgresql://" + text[len("postgres://") :]
    parts = urlsplit(text)
    expected = {"postgres": {"postgresql", "postgres"}}.get(scheme, {scheme})
    if parts.scheme.lower() not in expected:
        example = {
            "postgres": "postgresql://user:password@host:5432/dbname",
            "mysql": "mysql://user:password@host:3306/dbname",
        }[scheme]
        raise IngestError(f"Connection string must look like {example}.")
    host = parts.hostname or "localhost"
    default_port = 5432 if scheme == "postgres" else 3306
    port = parts.port or default_port
    user = unquote(parts.username or "")
    password = unquote(parts.password or "")
    database = (parts.path or "").lstrip("/")
    if not database:
        raise IngestError("The connection string is missing a database name.")
    return host, port, user, password, database


def _safe_error(exc: Exception, secrets: Iterable[str]) -> str:
    """Build a credential-free error message from a driver exception."""
    message = f"{type(exc).__name__}: {exc}"
    for secret in secrets:
        if secret:
            message = message.replace(secret, "***")
    message = message.replace("\n", " ").strip()
    return message[:300]


def _fetch_rows(cursor: Any, label: str) -> pd.DataFrame:
    """Read at most ``MAX_IMPORT_ROWS`` rows from an open DB-API cursor."""
    if cursor.description is None:
        raise IngestError(f"{label} returned no result set. Use a SELECT query.")
    columns = [str(description[0]) for description in cursor.description]
    collected: list[tuple] = []
    truncated = False
    while True:
        batch = cursor.fetchmany(5000)
        if not batch:
            break
        collected.extend(batch)
        if len(collected) >= MAX_IMPORT_ROWS:
            truncated = len(collected) > MAX_IMPORT_ROWS or bool(cursor.fetchmany(1))
            collected = collected[:MAX_IMPORT_ROWS]
            break
    if truncated:
        logger.warning(
            "%s: more than %d rows available, imported the first %d.",
            label,
            MAX_IMPORT_ROWS,
            MAX_IMPORT_ROWS,
        )
    if not collected:
        raise IngestError(f"{label} returned zero rows. Check the table name or query.")
    return pd.DataFrame(collected, columns=columns)


def ingest_database(req: ImportRequest) -> DatasetMeta:
    """Import rows from an existing SQLite, PostgreSQL or MySQL database."""
    kind = req.kind
    table = None
    query = None
    if req.query and req.query.strip():
        query = _validate_query(req.query)
    else:
        table = _validate_identifier(req.table, "table")

    label = f"{kind} table {table or '(query)'}"

    if kind == "sqlite":
        raw_path = (req.connection or "").strip()
        for prefix in ("sqlite:///", "sqlite://", "sqlite:"):
            if raw_path.startswith(prefix):
                raw_path = raw_path[len(prefix) :]
                break
        path = Path(raw_path).expanduser()
        if not path.is_file():
            raise IngestError(
                f"SQLite file not found: {path}. Use an absolute path to an "
                "existing .db / .sqlite file that is readable by this app."
            )
        uri = f"{path.resolve().as_uri()}?mode=ro"
        try:
            connection = sqlite3.connect(uri, uri=True)
        except sqlite3.Error as exc:
            raise IngestError(f"Could not open the SQLite file: {_safe_error(exc, [])}") from exc
        try:
            sql = query or f"SELECT * FROM {_quoted(table or '')}"
            try:
                cursor = connection.execute(sql)
                frame = _fetch_rows(cursor, label)
            except sqlite3.Error as exc:
                raise IngestError(
                    f"SQLite read failed for {label}: {_safe_error(exc, [])}."
                ) from exc
        finally:
            connection.close()
    elif kind == "postgres":
        import pg8000.dbapi  # local import keeps startup light

        host, port, user, password, database = _parse_url(req.connection, "postgres")
        try:
            connection = pg8000.dbapi.connect(
                host=host,
                port=port,
                user=user,
                password=password,
                database=database,
                timeout=15,
            )
        except Exception as exc:
            raise IngestError(
                f"Could not connect to PostgreSQL at {host}:{port}/{database}: "
                f"{_safe_error(exc, [password])}"
            ) from exc
        try:
            sql = query or f"SELECT * FROM {_quoted(table or '')}"
            try:
                cursor = connection.cursor()
                cursor.execute(sql)
                frame = _fetch_rows(cursor, label)
            except Exception as exc:
                raise IngestError(
                    f"PostgreSQL read failed for {label}: {_safe_error(exc, [password])}"
                ) from exc
        finally:
            try:
                connection.close()
            except Exception:  # pragma: no cover - closing must never mask errors
                pass
    else:  # mysql
        import pymysql

        host, port, user, password, database = _parse_url(req.connection, "mysql")
        try:
            connection = pymysql.connect(
                host=host,
                port=port,
                user=user,
                password=password,
                database=database,
                connect_timeout=15,
                charset="utf8mb4",
            )
        except Exception as exc:
            raise IngestError(
                f"Could not connect to MySQL at {host}:{port}/{database}: "
                f"{_safe_error(exc, [password])}"
            ) from exc
        try:
            sql = query or f"SELECT * FROM {_quoted(table or '', quote='`')}"
            try:
                cursor = connection.cursor()
                cursor.execute(sql)
                frame = _fetch_rows(cursor, label)
            except Exception as exc:
                raise IngestError(
                    f"MySQL read failed for {label}: {_safe_error(exc, [password])}"
                ) from exc
        finally:
            try:
                connection.close()
            except Exception:  # pragma: no cover
                pass

    return _ingest_frame(
        frame,
        filename=str(req.table or req.name).replace("$", "_"),
        name=req.name,
        currency=DEFAULT_CURRENCY,
        source=kind,
        label=label,
    )


def load_demo_dataset() -> DatasetMeta:
    """Load (once) the bundled 2024-25 demo CSV and return its metadata."""
    for meta in list_datasets():
        if meta.source == "demo":
            return meta

    sample = Path(SAMPLE_CSV)
    if not sample.is_file():
        script = Path(ROOT_DIR) / "scripts" / "generate_sample_data.py"
        if not script.is_file():
            raise IngestError(
                f"The demo file {sample} is missing and the generator "
                f"{script} does not exist. Run "
                "`python scripts/generate_sample_data.py` from the project root, "
                "then try again."
            )
        try:
            result = subprocess.run(
                [sys.executable, str(script)],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise IngestError(
                f"Could not run the demo data generator: {type(exc).__name__}. "
                "Run `python scripts/generate_sample_data.py` manually, then retry."
            ) from exc
        if not sample.is_file():
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            tail = detail[-1][:200] if detail else "no output"
            raise IngestError(
                f"The demo data generator did not create {sample}: {tail}. "
                "Run `python scripts/generate_sample_data.py` from the project "
                "root and check the error it prints."
            )

    try:
        data = sample.read_bytes()
    except OSError as exc:
        raise IngestError(
            f"Could not read the demo file {sample}: {exc.strerror or exc}."
        ) from exc

    return _ingest_frame(
        _read_csv(data, sample.name),
        filename=sample.name,
        name="Demo — 2024–25 Retail Sales",
        currency=DEFAULT_CURRENCY,
        source="demo",
        label=sample.name,
    )


# ---------------------------------------------------------------------------
# Metadata / reads
# ---------------------------------------------------------------------------


def _meta_from_row(row: sqlite3.Row) -> DatasetMeta:
    """Build a :class:`DatasetMeta` from a ``datasets`` row."""
    try:
        columns = json.loads(row["columns_json"] or "[]")
    except (TypeError, ValueError):
        columns = []
    if not isinstance(columns, list):
        columns = []
    return DatasetMeta(
        id=row["id"],
        name=row["name"],
        row_count=int(row["row_count"] or 0),
        date_min=row["date_min"],
        date_max=row["date_max"],
        currency=row["currency"] or DEFAULT_CURRENCY,
        source=row["source"] or "csv",
        columns=[str(column) for column in columns],
        created_at=row["created_at"],
    )


def list_datasets() -> list[DatasetMeta]:
    """Return every dataset, newest first."""
    _ensure_db()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM datasets ORDER BY created_at DESC, rowid DESC"
        ).fetchall()
    return [_meta_from_row(row) for row in rows]


def get_dataset(dataset_id: str) -> DatasetMeta:
    """Return one dataset's metadata; raise :class:`IngestError` if unknown."""
    _ensure_db()
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    if row is None:
        raise IngestError(f"Dataset {dataset_id!r} does not exist. Reload the dataset list.")
    return _meta_from_row(row)


def table_name_for(dataset_id: str) -> str:
    """Return the SQLite table holding a dataset's rows."""
    if not dataset_id or not _DATASET_ID_RE.match(str(dataset_id)):
        raise IngestError(
            f"Invalid dataset id {dataset_id!r}. Dataset ids are short hexadecimal slugs."
        )
    _, table = _dataset_table(dataset_id)
    return table


def delete_dataset(dataset_id: str) -> None:
    """Drop a dataset's table and metadata row; raise if it does not exist."""
    _ensure_db()
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT table_name FROM datasets WHERE id = ?", (dataset_id,)
        ).fetchone()
        if row is None:
            raise IngestError(f"Dataset {dataset_id!r} does not exist. Nothing to delete.")
        table = row["table_name"]
        if not isinstance(table, str) or not table.startswith("ds_"):
            raise IngestError(f"Dataset {dataset_id!r} has a corrupt table name.")
        conn.execute(f'DROP TABLE IF EXISTS "{table}"')
        conn.execute("DELETE FROM datasets WHERE id = ?", (dataset_id,))
    logger.info("Deleted dataset %s (table %s)", dataset_id, table)


def _dataset_table(dataset_id: str) -> tuple[DatasetMeta, str]:
    """Return metadata plus its table name, raising for unknown datasets."""
    meta = get_dataset(dataset_id)
    table = f"ds_{meta.id}"
    with db.get_conn() as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
    if exists is None:
        raise IngestError(
            f"Dataset {dataset_id!r} is registered but its table is missing. "
            "Delete it and import the file again."
        )
    return meta, table


def preview_dataset(dataset_id: str, limit: int = PREVIEW_ROWS) -> Preview:
    """Return the newest ``limit`` rows of a dataset for the preview table."""
    meta, table = _dataset_table(dataset_id)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = PREVIEW_ROWS
    limit = max(1, min(limit, 1000))

    selected = ", ".join(f'"{column}"' for column in TABLE_COLUMNS)
    with db.get_conn() as conn:
        rows = conn.execute(
            f'SELECT {selected} FROM "{table}" ORDER BY order_date DESC, rowid DESC LIMIT ?',
            (limit,),
        ).fetchall()
    return Preview(
        columns=list(TABLE_COLUMNS),
        rows=[[_python_value(value) for value in row] for row in rows],
        row_count=meta.row_count,
    )


def _distinct_values(conn: sqlite3.Connection, table: str, column: str) -> list[str]:
    """Sorted, non-empty distinct values for one dimension column."""
    statement = (
        f'SELECT DISTINCT "{column}" AS value FROM "{table}" '
        f'WHERE "{column}" IS NOT NULL AND TRIM("{column}") <> \'\' '
        f'ORDER BY value COLLATE NOCASE'
    )
    return [str(row["value"]) for row in conn.execute(statement).fetchall()]


def filter_options(dataset_id: str) -> FilterOptions:
    """Return the filter values available for a dataset."""
    meta, table = _dataset_table(dataset_id)
    with db.get_conn() as conn:
        bounds = conn.execute(
            f'SELECT MIN(order_date) AS lo, MAX(order_date) AS hi FROM "{table}"'
        ).fetchone()
        products_statement = (
            f'SELECT DISTINCT product AS value FROM "{table}" '
            f'WHERE product IS NOT NULL AND TRIM(product) <> \'\' '
        )
        products = [
            str(row["value"])
            for row in conn.execute(products_statement).fetchall()
        ]
        products.sort()  # case-sensitive alphabetical sort
        products = products[:PRODUCT_FILTER_LIMIT]
        options = FilterOptions(
            date_min=(bounds["lo"] if bounds else None) or meta.date_min,
            date_max=(bounds["hi"] if bounds else None) or meta.date_max,
            regions=_distinct_values(conn, table, "region"),
            categories=_distinct_values(conn, table, "category"),
            channels=_distinct_values(conn, table, "channel"),
            segments=_distinct_values(conn, table, "segment"),
            products=products,
        )
    return options
